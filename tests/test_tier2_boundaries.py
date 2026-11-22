"""Tier 2: Boundary, corner, and negative test cases across Features 1–14 (>= 70 checks)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from tests.fixtures import build_boundary_fixture, build_happy_path_fixture
from tests.helpers import (
    DOCS_DIR,
    EXCLUSION_REASONS_HIERARCHY,
    EXPORT_BASENAMES,
    IBGE_UF_TO_REGION,
    LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS,
    LiveDBTestCase,
    REPO_ROOT,
    SCRIPTS_DIR,
    SQL_DIR,
    build_isolated_env,
    compute_sha256_bytes,
    connect_test_db,
    create_or_reset_test_database,
    drop_test_database,
    execute_sql_file,
    query_all,
    query_one,
    query_scalar,
    read_parquet_and_csv,
    require_live_db,
    reset_test_schemas,
    run_download_with_mock_kaggle,
    run_export,
    run_load_bronze,
    run_pipeline,
    run_script,
)


class TestTier2StaticBoundaries(unittest.TestCase):
    """Tier 2 boundary & negative cases for Static/CLI Features (F1, F2, F3, F14 — 20 cases)."""

    # --- F1 Docker Compose (5 cases) ---
    def test_t2_f01_01_compose_pgport_5433_interpolation(self) -> None:
        compose = REPO_ROOT / "docker-compose.yml"
        docker_bin = shutil.which("docker")
        if not docker_bin:
            self.assertIn("${PGPORT:-5432}:5432", compose.read_text(encoding="utf-8"))
            return
        env = os.environ.copy()
        env["PGPORT"] = "5433"
        proc = subprocess.run(
            [docker_bin, "compose", "-f", str(compose), "config", "--format", "json"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cfg = json.loads(proc.stdout)
        ports = cfg["services"]["postgres"]["ports"]
        self.assertTrue(any(str(p.get("published")) == "5433" and int(p.get("target")) == 5432 for p in ports))

    def test_t2_f01_02_compose_custom_postgres_db_and_user_interpolation(self) -> None:
        compose = REPO_ROOT / "docker-compose.yml"
        docker_bin = shutil.which("docker")
        if not docker_bin:
            txt = compose.read_text(encoding="utf-8")
            self.assertIn("${POSTGRES_DB:-", txt)
            self.assertIn("${POSTGRES_USER:-", txt)
            return
        env = os.environ.copy()
        env["POSTGRES_DB"] = "custom_dw"
        env["POSTGRES_USER"] = "custom_user"
        proc = subprocess.run(
            [docker_bin, "compose", "-f", str(compose), "config", "--format", "json"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cfg = json.loads(proc.stdout)
        svc_env = cfg["services"]["postgres"]["environment"]
        self.assertEqual(svc_env["POSTGRES_DB"], "custom_dw")
        self.assertEqual(svc_env["POSTGRES_USER"], "custom_user")

    def test_t2_f01_03_compose_uses_env_var_substitution_not_hardcoded_secrets(self) -> None:
        txt = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("${POSTGRES_PASSWORD", txt)
        self.assertIn("${POSTGRES_USER", txt)

    def test_t2_f01_04_compose_declares_top_level_named_volume(self) -> None:
        txt = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("olist_pgdata:", txt)
        docker_bin = shutil.which("docker")
        if docker_bin:
            proc = subprocess.run(
                [docker_bin, "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "config", "--format", "json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0)
            cfg = json.loads(proc.stdout)
            self.assertIn("olist_pgdata", cfg.get("volumes", {}))

    def test_t2_f01_05_compose_config_quiet_validates_schema(self) -> None:
        docker_bin = shutil.which("docker")
        if not docker_bin:
            self.skipTest("docker CLI not in PATH")
        proc = subprocess.run(
            [docker_bin, "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "config", "-q"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    # --- F2 Environment & Git (5 cases) ---
    def test_t2_f02_01_git_check_ignore_blocks_secrets_venv_raw_csv_and_zips(self) -> None:
        for path in (".env", ".venv/bin/python", "data/raw/olist_orders_dataset.csv", "data/raw/olist.zip", "__pycache__/x.pyc"):
            proc = subprocess.run(
                ["git", "check-ignore", "-q", path],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"Path should be gitignored: {path}")

    def test_t2_f02_02_git_check_ignore_allows_gitkeep_placeholders(self) -> None:
        for path in ("data/raw/.gitkeep", "data/exports/.gitkeep"):
            proc = subprocess.run(
                ["git", "check-ignore", "-q", path],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, f".gitkeep must NOT be gitignored: {path}")

    def test_t2_f02_03_process_env_overrides_dotenv_in_scripts(self) -> None:
        for script_name in ("load_bronze.py", "run_pipeline.py", "export_gold_handoff.py"):
            spath = REPO_ROOT / "scripts" / script_name
            self.assertTrue(spath.is_file(), f"Missing required script: {spath}")
            src = spath.read_text(encoding="utf-8")
            self.assertIn("load_dotenv", src)
            self.assertNotIn("override=True", src)

    def test_t2_f02_04_unreachable_db_port_causes_nonzero_exit(self) -> None:
        export_script = SCRIPTS_DIR / "export_gold_handoff.py"
        self.assertTrue(export_script.is_file(), f"Missing required script: {export_script}")
        with tempfile.TemporaryDirectory() as tmp:
            env = build_isolated_env(
                exports_dir=Path(tmp),
                extra_env={
                    "PGHOST": "127.0.0.1",
                    "PGPORT": "59999",
                    "PGDATABASE": "olist_dw_test",
                    "POSTGRES_DB": "olist_dw_test",
                },
            )
            proc = run_script("scripts/export_gold_handoff.py", env=env, timeout=15)
            self.assertNotEqual(proc.returncode, 0, "Expected failure on unreachable PGPORT=59999")
            combined = (proc.stdout + "\n" + proc.stderr).lower()
            for bad_err in ("syntaxerror", "indentationerror", "can't open file", "no such file"):
                self.assertNotIn(bad_err, combined, f"Unexpected script/syntax failure: {combined}")
            self.assertTrue(
                any(
                    tok in combined
                    for tok in (
                        "connect",
                        "connection",
                        "59999",
                        "refused",
                        "psycopg",
                        "operationalerror",
                        "postgres",
                        "database",
                        "timeout",
                        "unreachable",
                    )
                ),
                f"Expected DB/connection error context in output, got: {combined}",
            )

    def test_t2_f02_05_git_status_does_not_expose_env_or_raw_csvs(self) -> None:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0)
        for line in proc.stdout.splitlines():
            path_part = line[3:].strip()
            self.assertNotEqual(path_part, ".env")
            self.assertFalse(path_part.startswith("data/raw/") and path_part.endswith(".csv"))

    # --- F3 Kaggle Download (5 cases) ---
    def _assert_download_cli_failure(
        self,
        proc: subprocess.CompletedProcess[str],
        expected_tokens: tuple[str, ...],
        context: str,
    ) -> None:
        self.assertNotEqual(proc.returncode, 0, f"Expected non-zero exit ({context})")
        combined = (proc.stdout + "\n" + proc.stderr).lower()
        for bad_err in ("syntaxerror", "indentationerror", "can't open file", "no such file"):
            self.assertNotIn(bad_err, combined, f"Unexpected script/syntax error ({context}): {combined}")
        self.assertTrue(
            any(tok in combined for tok in expected_tokens),
            f"Expected diagnostic context {expected_tokens} ({context}), got: {combined}",
        )

    def test_t2_f03_01_download_negative_missing_all_credentials(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "empty_home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(raw, home, mock_kaggle_pkg=False, cwd=cwd)
            self._assert_download_cli_failure(
                proc, ("kaggle", "cred", "manual", "token"), "missing all credentials"
            )

    def test_t2_f03_02_download_negative_partial_username_without_key(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw,
                home,
                kaggle_env={"KAGGLE_USERNAME": "only_user"},
                mock_kaggle_pkg=True,
                cwd=cwd,
            )
            self._assert_download_cli_failure(
                proc, ("kaggle", "cred", "manual", "token"), "partial KAGGLE_USERNAME without KAGGLE_KEY"
            )

    def test_t2_f03_03_download_negative_missing_1_of_6_csvs(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw,
                home,
                kaggle_env={"KAGGLE_API_TOKEN": "tok"},
                mock_kaggle_pkg=True,
                mock_mode="missing_one",
                cwd=cwd,
            )
            self._assert_download_cli_failure(
                proc, ("missing", "invalid", "csv"), "missing 1 of 6 CSVs"
            )

    def test_t2_f03_04_download_negative_zero_byte_csv(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw,
                home,
                kaggle_env={"KAGGLE_API_TOKEN": "tok"},
                mock_kaggle_pkg=True,
                mock_mode="empty_one",
                cwd=cwd,
            )
            self._assert_download_cli_failure(
                proc, ("empty", "invalid", "0 bytes", "csv"), "zero-byte CSV"
            )

    def test_t2_f03_05_download_negative_whitespace_access_token(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            (home / ".kaggle").mkdir(parents=True)
            cwd.mkdir()
            (home / ".kaggle" / "access_token").write_text("   \t\n", encoding="utf-8")
            proc = run_download_with_mock_kaggle(raw, home, mock_kaggle_pkg=True, cwd=cwd)
            self._assert_download_cli_failure(
                proc, ("kaggle", "cred", "manual", "token"), "whitespace access_token"
            )

    # --- F14 Docs (5 cases) ---
    def _read_doc(self, path: Path) -> str:
        self.assertTrue(path.is_file(), f"Missing required documentation file: {path}")
        return path.read_text(encoding="utf-8")

    def test_t2_f14_01_docs_specify_delivered_date_pit_only_rule(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        self.assertIn("order_delivered_customer_date", doc)
        self.assertTrue(
            any(tok in doc for tok in ("point-in-time", "point in time", "pit", "cutoff")),
            "Expected explicit point-in-time cutoff rule for order_delivered_customer_date",
        )

    def test_t2_f14_02_docs_document_all_5_ibge_regions(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md")
        for reg in ("N", "NE", "CO", "SE", "S"):
            self.assertRegex(doc, rf"\b{reg}\b")

    def test_t2_f14_03_docs_document_same_day_is_late_zero(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        self.assertIn("is_late", doc)
        self.assertTrue(
            any(tok in doc for tok in ("mismo día", "same day", "same-day", "posterior", ">")),
            "Expected explicit same-day on-time / strict > boundary rule in data_dictionary.md",
        )

    def test_t2_f14_04_readme_documents_all_4_kaggle_auth_options(self) -> None:
        readme = self._read_doc(REPO_ROOT / "README.md").lower()
        for key in ("kaggle.json", "access_token", "kaggle_api_token", "kaggle_username", "kaggle_key"):
            self.assertIn(key, readme)

    def test_t2_f14_05_docs_match_exact_export_filenames(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        for base in EXPORT_BASENAMES:
            self.assertIn(base, doc)


class TestTier2LiveDBBoundaries(LiveDBTestCase):
    """Tier 2 boundary & corner cases on `build_boundary_fixture()` (read-mostly + rolled-back constraint probes)."""

    manifest: dict

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.fixture = build_boundary_fixture()
        cls.manifest = cls.fixture.write_to_dir(cls.raw_dir)
        proc = run_pipeline(cls.db_cfg, cls.raw_dir, cls.exports_dir)
        if proc.returncode != 0:
            raise AssertionError(
                f"Boundary fixture run_pipeline.py failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        exp_proc = run_export(cls.db_cfg, cls.exports_dir)
        if exp_proc.returncode != 0:
            raise AssertionError(
                f"Boundary fixture export_gold_handoff.py failed (rc={exp_proc.returncode}):\n"
                f"STDOUT:\n{exp_proc.stdout}\nSTDERR:\n{exp_proc.stderr}"
            )
        cls.conn = connect_test_db(cls.db_cfg)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "conn"):
            cls.conn.close()
        super().tearDownClass()

    # --- F4 Schema Init Boundaries (4 cases here + 1 bad-creds negative in Lifecycle class) ---
    def test_t2_f04_01_rerun_create_schemas_preserves_existing_rows(self) -> None:
        before = query_scalar(self.conn, "SELECT COUNT(*) FROM bronze.orders;")
        execute_sql_file(self.conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
        after = query_scalar(self.conn, "SELECT COUNT(*) FROM bronze.orders;")
        self.assertEqual(before, after)

    def test_t2_f04_02_create_schemas_has_no_destructive_drop(self) -> None:
        txt = (SQL_DIR / "00_init" / "01_create_schemas.sql").read_text(encoding="utf-8").lower()
        self.assertNotIn("drop schema", txt)

    def test_t2_f04_03_no_pipeline_tables_created_in_public_schema(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public';",
        )
        self.assertEqual(rows, [], f"Unexpected objects in public schema: {rows}")

    def test_t2_f04_04_schema_names_exact_lowercase(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT schema_name FROM information_schema.schemata "
            "WHERE schema_name IN ('bronze', 'silver', 'gold');",
        )
        self.assertEqual({r["schema_name"] for r in rows}, {"bronze", "silver", "gold"})

    # --- F5 Bronze DDL Boundaries (5 cases) ---
    def test_t2_f05_01_bronze_orders_accepts_null_and_empty_dates(self) -> None:
        row = query_one(
            self.conn,
            "SELECT order_approved_at, order_delivered_carrier_date, order_delivered_customer_date, "
            "order_estimated_delivery_date FROM bronze.orders WHERE order_id = 'ord_excl_not_approved';",
        )
        self.assertTrue(row["order_approved_at"] in (None, ""))

    def test_t2_f05_02_bronze_products_stores_float_strings_and_empty_as_text(self) -> None:
        row = query_one(
            self.conn,
            "SELECT product_name_lenght, product_weight_g FROM bronze.products WHERE product_id = 'prod_float';",
        )
        self.assertEqual(row["product_name_lenght"], "40.0")
        self.assertEqual(row["product_weight_g"], "500.0")

    def test_t2_f05_03_bronze_ingestion_log_rejects_null_required_fields(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.NotNullViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO bronze.ingestion_log (table_name, source_file, row_count, file_sha256) "
                    "VALUES (NULL, 'x.csv', 1, repeat('a', 64));"
                )

    def test_t2_f05_04_bronze_ingestion_log_rejects_overlong_sha256(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.StringDataRightTruncation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO bronze.ingestion_log (table_name, source_file, row_count, file_sha256) "
                    "VALUES ('bronze.orders', 'x.csv', 1, repeat('a', 65));"
                )

    def test_t2_f05_05_bronze_products_retains_kaggle_typos(self) -> None:
        cols = {
            r["column_name"]
            for r in query_all(
                self.conn,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'bronze' AND table_name = 'products';",
            )
        }
        self.assertIn("product_name_lenght", cols)
        self.assertIn("product_description_lenght", cols)

    # --- F6 Bronze Loader Boundaries (2 read checks here + 3 negative/reload in Lifecycle class) ---
    def test_t2_f06_01_utf8_bom_hashed_in_sha256_and_stripped_from_bronze_rows(self) -> None:
        csv_path = self.raw_dir / "product_category_name_translation.csv"
        raw_bytes = csv_path.read_bytes()
        self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
        expected_sha = compute_sha256_bytes(csv_path)
        logged_sha = query_scalar(
            self.conn,
            "SELECT file_sha256 FROM bronze.ingestion_log "
            "WHERE table_name IN ('bronze.category_translation', 'category_translation') "
            "ORDER BY log_id DESC LIMIT 1;",
        )
        self.assertEqual(logged_sha, expected_sha)
        pt_names = [
            r["product_category_name"]
            for r in query_all(self.conn, "SELECT product_category_name FROM bronze.category_translation;")
        ]
        self.assertTrue(all("\ufeff" not in name for name in pt_names))
        self.assertIn("cama_mesa_banho", pt_names)

    def test_t2_f06_02_quoted_csv_fields_with_commas_and_apostrophes_intact(self) -> None:
        cust_city = query_scalar(
            self.conn,
            "SELECT customer_city FROM bronze.customers WHERE customer_id = 'cust_zip4';",
        )
        sel_quoted = query_scalar(
            self.conn,
            "SELECT seller_city FROM bronze.sellers WHERE seller_id = 'sel_quoted';",
        )
        sel_comma = query_scalar(
            self.conn,
            "SELECT seller_city FROM bronze.sellers WHERE seller_id = 'sel_comma';",
        )
        self.assertEqual(cust_city, "  Sao   Jose, d'Oeste  ")
        self.assertEqual(sel_quoted, "santa barbara d'oeste")
        self.assertEqual(sel_comma, "rio de janeiro, brasil")

    # --- F7 Silver DDL Constraint Boundaries (5 cases) ---
    def test_t2_f07_01_silver_orders_rejects_duplicate_pk(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.UniqueViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO silver.orders (order_id, customer_id, order_status, order_purchase_timestamp) "
                    "VALUES ('ord_clean_carrier', 'cust_zip_lead0', 'delivered', '2018-03-04 08:00:00');"
                )

    def test_t2_f07_02_silver_order_items_rejects_duplicate_composite_pk(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.UniqueViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO silver.order_items "
                    "(order_id, order_item_id, product_id, seller_id, shipping_limit_date, price, freight_value) "
                    "VALUES ('ord_clean_carrier', 1, 'prod_float', 'sel_shared_loc', '2018-03-06 10:00:00', 10.00, 5.00);"
                )

    def test_t2_f07_03_silver_order_items_rejects_orphan_fk(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO silver.order_items "
                    "(order_id, order_item_id, product_id, seller_id, shipping_limit_date, price, freight_value) "
                    "VALUES ('ord_clean_carrier', 99, 'missing_prod_id', 'sel_shared_loc', '2018-03-06 10:00:00', 10.00, 5.00);"
                )

    def test_t2_f07_04_silver_order_audit_rejects_invalid_exclusion_reason(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.CheckViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "UPDATE silver.order_audit SET exclusion_reason = 'invalid_reason' "
                    "WHERE order_id = 'ord_clean_carrier';"
                )

    def test_t2_f07_05_silver_products_allows_zero_weight_and_null_dims(self) -> None:
        row_null = query_one(
            self.conn,
            "SELECT product_weight_g, product_length_cm, product_height_cm, product_width_cm "
            "FROM silver.products WHERE product_id = 'prod_null_dims';",
        )
        self.assertIsNone(row_null["product_weight_g"])
        self.assertIsNone(row_null["product_length_cm"])

        row_zero = query_one(
            self.conn,
            "SELECT product_weight_g FROM silver.products WHERE product_id = 'prod_untranslated';",
        )
        self.assertEqual(row_zero["product_weight_g"], Decimal("0.00"))

    # --- F8 Silver Cleaning & Audit Hierarchy Boundaries (5 cases) ---
    def test_t2_f08_01_float_strings_and_whitespace_cast_cleanly(self) -> None:
        p_float = query_one(
            self.conn,
            "SELECT product_name_length, product_description_length, product_photos_qty "
            "FROM silver.products WHERE product_id = 'prod_float';",
        )
        self.assertEqual(p_float["product_name_length"], 40)
        self.assertEqual(p_float["product_description_length"], 287)
        self.assertEqual(p_float["product_photos_qty"], 1)

        p_null = query_one(
            self.conn,
            "SELECT product_name_length, product_description_length "
            "FROM silver.products WHERE product_id = 'prod_null_dims';",
        )
        self.assertIsNone(p_null["product_name_length"])
        self.assertIsNone(p_null["product_description_length"])

        item_id = query_scalar(
            self.conn,
            "SELECT order_item_id FROM silver.order_items WHERE order_id = 'ord_anom_carrier_lt_app';",
        )
        self.assertEqual(item_id, 1)

    def test_t2_f08_02_lpad_zip_upper_uf_and_collapsed_city(self) -> None:
        row = query_one(
            self.conn,
            "SELECT customer_zip_code_prefix, customer_city, customer_state "
            "FROM silver.customers WHERE customer_id = 'cust_zip4';",
        )
        self.assertEqual(row["customer_zip_code_prefix"], "01234")
        self.assertEqual(row["customer_city"], "sao jose, d'oeste")
        self.assertEqual(row["customer_state"], "SP")

    def test_t2_f08_03_category_translation_fallbacks_to_unknown(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT product_id, category_name_en FROM silver.products "
            "WHERE product_id IN ('prod_null_dims', 'prod_untranslated', 'prod_untranslated_2');",
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["category_name_en"] == "unknown" for r in rows))

    def test_t2_f08_04_exclusion_reason_9_values_and_strict_precedence(self) -> None:
        expected = {
            "ord_excl_not_approved": (False, "not_approved"),
            "ord_excl_not_approved_delivered": (False, "not_approved"),
            "ord_excl_no_items_canceled": (False, "no_items"),
            "ord_excl_no_items_delivered": (False, "no_items"),
            "ord_excl_not_delivered_shipped": (False, "not_delivered_status"),
            "ord_excl_missing_delivery": (False, "missing_delivery_date"),
            "ord_excl_missing_estimated": (False, "missing_estimated_date"),
            "ord_excl_seq_app_before_purch": (False, "impossible_seq_approved_before_purchase"),
            "ord_excl_seq_deliv_before_app": (False, "impossible_seq_delivered_before_approved"),
            "ord_excl_seq_est_before_app": (False, "impossible_seq_estimated_before_approved"),
            "ord_clean_carrier": (True, "evaluable"),
        }
        rows = query_all(
            self.conn,
            "SELECT order_id, is_evaluable, exclusion_reason FROM silver.order_audit "
            "WHERE order_id = ANY(%s);",
            (list(expected.keys()),),
        )
        actual = {r["order_id"]: (r["is_evaluable"], r["exclusion_reason"]) for r in rows}
        self.assertEqual(actual, expected)
        # Ensure all 9 distinct values exist in silver.order_audit
        distinct_reasons = {
            r["exclusion_reason"]
            for r in query_all(self.conn, "SELECT DISTINCT exclusion_reason FROM silver.order_audit;")
        }
        self.assertEqual(distinct_reasons, set(EXCLUSION_REASONS_HIERARCHY))

    def test_t2_f08_05_carrier_date_anomaly_flags_without_excluding(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT order_id, has_carrier_date_anomaly, is_evaluable, exclusion_reason "
            "FROM silver.order_audit WHERE order_id IN "
            "('ord_anom_carrier_lt_app', 'ord_anom_deliv_lt_carrier', 'ord_anom_carrier_null', 'ord_clean_carrier');",
        )
        by_id = {r["order_id"]: r for r in rows}
        for anom_id in ("ord_anom_carrier_lt_app", "ord_anom_deliv_lt_carrier", "ord_anom_carrier_null"):
            self.assertTrue(by_id[anom_id]["has_carrier_date_anomaly"])
            self.assertTrue(by_id[anom_id]["is_evaluable"])
            self.assertEqual(by_id[anom_id]["exclusion_reason"], "evaluable")
        self.assertFalse(by_id["ord_clean_carrier"]["has_carrier_date_anomaly"])
        self.assertTrue(by_id["ord_clean_carrier"]["is_evaluable"])

    # --- F9 Gold Dimension Boundaries (5 cases) ---
    def test_t2_f09_01_dim_date_dynamic_bounds_cover_2016_to_2025(self) -> None:
        bounds = query_one(
            self.conn, "SELECT MIN(full_date) AS min_d, MAX(full_date) AS max_d FROM gold.dim_date;"
        )
        self.assertLessEqual(str(bounds["min_d"]), "2016-09-01")
        self.assertGreaterEqual(str(bounds["max_d"]), "2025-12-31")

    def test_t2_f09_02_dim_product_volume_null_when_dims_null(self) -> None:
        vol = query_scalar(
            self.conn, "SELECT volume_cm3 FROM gold.dim_product WHERE product_id = 'prod_null_dims';"
        )
        self.assertIsNone(vol)

    def test_t2_f09_03_all_27_ibge_ufs_map_accurately_to_5_regions(self) -> None:
        rows = query_all(self.conn, "SELECT DISTINCT state, region FROM gold.dim_location;")
        by_state = {r["state"]: r["region"] for r in rows}
        self.assertEqual(set(by_state.keys()), set(IBGE_UF_TO_REGION.keys()))
        for uf, expected_reg in IBGE_UF_TO_REGION.items():
            self.assertEqual(by_state[uf], expected_reg, f"Region mismatch for UF {uf}")

    def test_t2_f09_04_dim_location_rejects_invalid_region_check_constraint(self) -> None:
        import psycopg  # noqa: PLC0415

        with self.assertRaises(psycopg.errors.CheckViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO gold.dim_location (zip_code_prefix, city, state, region) "
                    "VALUES ('99999', 'test', 'XX', 'ZZ');"
                )

    def test_t2_f09_05_dim_location_unique_deduplicates_normalized_customer_seller(self) -> None:
        import psycopg  # noqa: PLC0415

        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.dim_location "
            "WHERE zip_code_prefix = '01001' AND city = 'sao paulo' AND state = 'SP';",
        )
        self.assertEqual(cnt, 1)
        with self.assertRaises(psycopg.errors.UniqueViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO gold.dim_location (zip_code_prefix, city, state, region) "
                    "VALUES ('01001', 'sao paulo', 'SP', 'SE');"
                )

    # --- F10 Gold Fact Boundaries (5 cases) ---
    def test_t2_f10_01_multiseller_tie_break_and_sum_price_precedence(self) -> None:
        tie_row = query_one(
            self.conn,
            "SELECT primary_seller_id, seller_count, is_multi_seller, item_count "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_tie';",
        )
        self.assertEqual(tie_row["primary_seller_id"], "sel_tie_a")
        self.assertEqual(tie_row["seller_count"], 2)
        self.assertTrue(tie_row["is_multi_seller"])
        self.assertEqual(tie_row["item_count"], 3)

        sum_row = query_one(
            self.conn,
            "SELECT primary_seller_id FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_sum_wins';",
        )
        self.assertEqual(sum_row["primary_seller_id"], "sel_tie_z")

    def test_t2_f10_02_multiseller_interstate_and_route_state_pair_boundaries(self) -> None:
        r_multi = query_one(
            self.conn,
            "SELECT primary_seller_state, distinct_seller_state_count, is_interstate, route_state_pair "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_local_primary_remote_sec';",
        )
        self.assertEqual(r_multi["primary_seller_state"], "SP")
        self.assertEqual(r_multi["distinct_seller_state_count"], 2)
        self.assertTrue(r_multi["is_interstate"])
        self.assertEqual(r_multi["route_state_pair"], "MULTI->SP")

        r_rj = query_one(
            self.conn,
            "SELECT distinct_seller_state_count, is_interstate, route_state_pair "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_same_remote_state';",
        )
        self.assertEqual(r_rj["distinct_seller_state_count"], 1)
        self.assertTrue(r_rj["is_interstate"])
        self.assertEqual(r_rj["route_state_pair"], "RJ->SP")

        r_sp = query_one(
            self.conn,
            "SELECT distinct_seller_state_count, is_interstate, route_state_pair "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_same_local_state';",
        )
        self.assertEqual(r_sp["distinct_seller_state_count"], 1)
        self.assertFalse(r_sp["is_interstate"])
        self.assertEqual(r_sp["route_state_pair"], "SP->SP")

    def test_t2_f10_03_freight_ratio_zero_when_total_price_zero(self) -> None:
        for oid in ("ord_price_zero", "ord_price_freight_zero"):
            fr = query_scalar(
                self.conn,
                "SELECT freight_ratio FROM gold.fact_order_delivery WHERE order_id = %s;",
                (oid,),
            )
            self.assertEqual(fr, Decimal("0.000000"))

    def test_t2_f10_04_target_same_day_next_day_early_and_zero_promised(self) -> None:
        sd = query_one(
            self.conn,
            "SELECT is_late, delay_days FROM gold.fact_order_delivery WHERE order_id = 'ord_sameday_ontime';",
        )
        self.assertEqual((sd["is_late"], sd["delay_days"]), (0, 0))

        nd = query_one(
            self.conn,
            "SELECT is_late, delay_days FROM gold.fact_order_delivery WHERE order_id = 'ord_nextday_late';",
        )
        self.assertEqual((nd["is_late"], nd["delay_days"]), (1, 1))

        early = query_one(
            self.conn,
            "SELECT is_late, delay_days FROM gold.fact_order_delivery WHERE order_id = 'ord_early';",
        )
        self.assertEqual((early["is_late"], early["delay_days"]), (0, -3))

        zp = query_one(
            self.conn,
            "SELECT promised_days_from_approval, approval_delay_hours, is_late "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_zero_promised';",
        )
        self.assertEqual(zp["promised_days_from_approval"], 0)
        self.assertEqual(zp["approval_delay_hours"], Decimal("0.00"))
        self.assertEqual(zp["is_late"], 0)

    def test_t2_f10_05_null_dim_coalesce_and_non_evaluable_null_targets(self) -> None:
        row_dims = query_one(
            self.conn,
            "SELECT total_weight_g, max_item_weight_g, total_volume_cm3, primary_category_en "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_null_dims';",
        )
        self.assertEqual(Decimal(row_dims["total_weight_g"]), Decimal("0"))
        self.assertEqual(Decimal(row_dims["max_item_weight_g"]), Decimal("0"))
        self.assertEqual(Decimal(row_dims["total_volume_cm3"]), Decimal("0"))
        self.assertEqual(row_dims["primary_category_en"], "unknown")

        bad_targets = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.fact_order_delivery "
            "WHERE NOT is_evaluable AND (is_late IS NOT NULL OR delay_days IS NOT NULL);",
        )
        self.assertEqual(bad_targets, 0)

    # --- F11 Gold Handoff Views Boundaries (4 read checks + 1 MISMATCH check in Negative class) ---
    def test_t2_f11_01_modeling_base_omits_all_5_leaky_and_audit_columns(self) -> None:
        cols = {
            r["column_name"]
            for r in query_all(
                self.conn,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'gold' AND table_name = 'vw_orders_modeling_base';",
            )
        }
        for col in LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS:
            self.assertNotIn(col, cols)

    def test_t2_f11_02_modeling_base_breaks_timestamp_tie_by_order_id_asc(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT order_id FROM gold.vw_orders_modeling_base "
            "WHERE order_id IN ('ord_tie_ts_a', 'ord_tie_ts_b');",
        )
        self.assertEqual([r["order_id"] for r in rows], ["ord_tie_ts_a", "ord_tie_ts_b"])

    def test_t2_f11_03_monthly_delay_audit_unapproved_bucket_and_zero_evaluable_month(self) -> None:
        rows = query_all(self.conn, "SELECT * FROM gold.vw_monthly_delay_audit;")
        by_ym = {r["approval_year_month"]: r for r in rows}
        self.assertIn("UNAPPROVED", by_ym)
        self.assertEqual(by_ym["UNAPPROVED"]["total_orders"], 2)
        self.assertEqual(by_ym["UNAPPROVED"]["evaluable_orders"], 0)
        # Feb 2018 has only excluded orders -> zero evaluable orders must not crash or divide by zero
        self.assertIn("2018-02", by_ym)
        self.assertEqual(by_ym["2018-02"]["evaluable_orders"], 0)

    def test_t2_f11_05_itemless_and_all_orders_sum_to_bronze_orders_in_audit_view(self) -> None:
        audit_sum = query_scalar(self.conn, "SELECT SUM(total_orders) FROM gold.vw_monthly_delay_audit;")
        bronze_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM bronze.orders;")
        self.assertEqual(audit_sum, bronze_cnt)

    # --- F13 Export Boundary checks (2 read checks here + lifecycle/negative in Negative class) ---
    def test_t2_f13_03_export_overwrite_clean_on_rerun(self) -> None:
        before_mod, _ = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        proc2 = run_export(self.db_cfg, self.exports_dir)
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        after_mod, _ = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        self.assertEqual(len(before_mod), len(after_mod))

    def test_t2_f13_04_export_preserves_edge_strings_and_zero_freight_ratio(self) -> None:
        df_mod, _ = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        row_df = df_mod[df_mod["order_id"] == "ord_ms_multi_df_zero_price"]
        self.assertEqual(len(row_df), 1)
        self.assertEqual(row_df.iloc[0]["route_state_pair"], "MULTI->DF")
        self.assertAlmostEqual(float(row_df.iloc[0]["freight_ratio"]), 0.0)

        df_audit, _ = read_parquet_and_csv(self.exports_dir, "vw_monthly_delay_audit")
        self.assertIn("UNAPPROVED", set(df_audit["approval_year_month"]))


class TestTier2LiveDBNegativeAndLifecycle(unittest.TestCase):
    """Isolated destructive/negative Live-DB boundary tests (F4, F6, F11, F12, F13 — 12 cases)."""

    db_cfg: dict

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.db_cfg = require_live_db()

    def _fresh_happy_db(self, tmp_path: Path) -> tuple[Path, Path]:
        create_or_reset_test_database(self.db_cfg)
        raw_dir = tmp_path / "raw"
        exports_dir = tmp_path / "exports"
        build_happy_path_fixture().write_to_dir(raw_dir)
        proc = run_pipeline(self.db_cfg, raw_dir, exports_dir)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return raw_dir, exports_dir

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "db_cfg"):
            try:
                drop_test_database(cls.db_cfg)
            except Exception:
                pass
        super().tearDownClass()

    def _assert_script_negative_exit(
        self,
        proc: subprocess.CompletedProcess[str],
        expected_tokens: tuple[str, ...],
        context: str,
        forbid_no_such_file: bool = True,
    ) -> None:
        self.assertNotEqual(proc.returncode, 0, f"Expected non-zero exit ({context})")
        combined = (proc.stdout + "\n" + proc.stderr).lower()
        forbidden = ["syntaxerror", "indentationerror", "can't open file"]
        if forbid_no_such_file:
            forbidden.append("no such file")
        for bad_err in forbidden:
            self.assertNotIn(bad_err, combined, f"Unexpected script/syntax error ({context}): {combined}")
        self.assertTrue(
            any(tok in combined for tok in expected_tokens),
            f"Expected diagnostic context {expected_tokens} ({context}), got: {combined}",
        )

    def test_t2_f04_05_bad_db_password_causes_nonzero_exit(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "load_bronze.py").is_file(), "Missing scripts/load_bronze.py")
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            build_happy_path_fixture().write_to_dir(raw_dir)
            bad_cfg = dict(self.db_cfg)
            bad_cfg["password"] = "definitely_wrong_password_123"
            env = build_isolated_env(db_cfg=bad_cfg, raw_dir=raw_dir)
            proc = run_script("scripts/load_bronze.py", env=env, timeout=15)
            self._assert_script_negative_exit(
                proc,
                ("password", "auth", "psycopg", "operationalerror", "postgres", "connection", "failed"),
                "bad DB password",
            )

    def test_t2_f06_03_load_bronze_missing_csv_exits_nonzero(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "load_bronze.py").is_file(), "Missing scripts/load_bronze.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir, _ = self._fresh_happy_db(tmp_path)
            (raw_dir / "olist_sellers_dataset.csv").unlink()
            proc = run_load_bronze(self.db_cfg, raw_dir)
            self._assert_script_negative_exit(
                proc,
                ("olist_sellers_dataset.csv", "missing", "not found", "no such file", "csv"),
                "missing CSV in load_bronze",
                forbid_no_such_file=False,
            )

    def test_t2_f06_04_load_bronze_malformed_csv_rolls_back_and_exits_nonzero(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "load_bronze.py").is_file(), "Missing scripts/load_bronze.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir, _ = self._fresh_happy_db(tmp_path)
            (raw_dir / "olist_sellers_dataset.csv").write_text(
                "seller_id,seller_zip_code_prefix,seller_city,seller_state\nbad_only_2_cols,01001\n",
                encoding="utf-8",
            )
            proc = run_load_bronze(self.db_cfg, raw_dir)
            self._assert_script_negative_exit(
                proc,
                ("extra data", "missing data", "copy", "column", "psycopg", "dataerror", "invalid", "error", "olist_sellers_dataset.csv"),
                "malformed CSV in load_bronze",
            )
            with connect_test_db(self.db_cfg) as conn:
                # Per-table transaction rolled back -> previous 3 sellers preserved
                cnt = query_scalar(conn, "SELECT COUNT(*) FROM bronze.sellers;")
                self.assertEqual(cnt, 3)

    def test_t2_f06_05_load_bronze_rerun_truncates_stale_rows_and_appends_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir, _ = self._fresh_happy_db(tmp_path)
            # Rewrite fixture with fewer orders (keep only 1 order)
            fb = build_happy_path_fixture()
            fb.orders = fb.orders[:1]
            fb.order_items = fb.order_items[:1]
            fb.write_to_dir(raw_dir)
            proc = run_load_bronze(self.db_cfg, raw_dir)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with connect_test_db(self.db_cfg) as conn:
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM bronze.orders;"), 1)
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM bronze.ingestion_log;"), 12)

    def test_t2_f11_04_reconciliation_flips_to_mismatch_on_item_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                conn.execute("DELETE FROM gold.fact_order_items WHERE order_id = 'ord_hp_1';")
                conn.commit()
                row = query_one(
                    conn,
                    "SELECT status, diff_silver_gold FROM gold.vw_layer_reconciliation "
                    "WHERE metric_name = 'order_item_count';",
                )
                self.assertEqual(row["status"], "MISMATCH")
                self.assertNotEqual(Decimal(row["diff_silver_gold"]), Decimal("0"))

    def test_t2_f12_01_dq_fails_on_duplicate_fact_row(self) -> None:
        import psycopg  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                pk_name = query_scalar(
                    conn,
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'gold.fact_order_delivery'::regclass AND contype = 'p';",
                )
                conn.execute(f"ALTER TABLE gold.fact_order_delivery DROP CONSTRAINT {pk_name};")
                conn.execute(
                    "INSERT INTO gold.fact_order_delivery SELECT * FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_1';"
                )
                conn.commit()
                with self.assertRaises(psycopg.errors.RaiseException):
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t2_f12_02_dq_fails_on_reconciliation_mismatch(self) -> None:
        import psycopg  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                conn.execute("DELETE FROM gold.fact_order_items WHERE order_id = 'ord_hp_1';")
                conn.commit()
                with self.assertRaises(psycopg.errors.RaiseException):
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t2_f12_03_dq_fails_on_corrupted_is_late(self) -> None:
        import psycopg  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                conn.execute(
                    "UPDATE gold.fact_order_delivery SET is_late = 0 WHERE order_id = 'ord_hp_2';"
                )
                conn.commit()
                with self.assertRaises(psycopg.errors.RaiseException):
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t2_f12_04_dq_fails_on_invalid_null_on_evaluable_order(self) -> None:
        import psycopg  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                conn.execute(
                    "UPDATE gold.fact_order_delivery SET delay_days = NULL WHERE order_id = 'ord_hp_1';"
                )
                conn.commit()
                with self.assertRaises(psycopg.errors.RaiseException):
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t2_f12_05_dq_fails_on_missing_ingestion_log(self) -> None:
        import psycopg  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            self._fresh_happy_db(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                conn.execute("DELETE FROM bronze.ingestion_log WHERE table_name IN ('bronze.orders', 'orders');")
                conn.commit()
                with self.assertRaises(psycopg.errors.RaiseException):
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t2_f13_01_idempotent_double_run_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir, exports_dir = self._fresh_happy_db(Path(tmp))
            proc2 = run_pipeline(self.db_cfg, raw_dir, exports_dir)
            self.assertEqual(proc2.returncode, 0, proc2.stderr + proc2.stdout)
            with connect_test_db(self.db_cfg) as conn:
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM silver.orders;"), 5)
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM gold.fact_order_delivery;"), 5)
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM bronze.ingestion_log;"), 12)

    def test_t2_f13_02_run_pipeline_aborts_on_missing_csv(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "run_pipeline.py").is_file(), "Missing scripts/run_pipeline.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            create_or_reset_test_database(self.db_cfg)
            raw_dir = tmp_path / "raw"
            exports_dir = tmp_path / "exports"
            build_happy_path_fixture().write_to_dir(raw_dir)
            (raw_dir / "olist_products_dataset.csv").unlink()
            proc = run_pipeline(self.db_cfg, raw_dir, exports_dir)
            self._assert_script_negative_exit(
                proc,
                ("olist_products_dataset.csv", "missing", "not found", "no such file", "csv"),
                "missing CSV in run_pipeline",
                forbid_no_such_file=False,
            )

    def test_t2_f13_05_export_fails_cleanly_on_uninitialized_db(self) -> None:
        self.assertTrue(
            (SCRIPTS_DIR / "export_gold_handoff.py").is_file(),
            "Missing scripts/export_gold_handoff.py",
        )
        with tempfile.TemporaryDirectory() as tmp:
            create_or_reset_test_database(self.db_cfg)
            with connect_test_db(self.db_cfg) as conn:
                reset_test_schemas(conn)
            proc = run_export(self.db_cfg, Path(tmp) / "exports")
            self._assert_script_negative_exit(
                proc,
                ("does not exist", "undefinedtable", "relation", "gold", "bronze", "psycopg", "schema"),
                "uninitialized DB in export_gold_handoff",
            )
