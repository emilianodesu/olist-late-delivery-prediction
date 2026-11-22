"""Tier 3: Pairwise cross-feature combinatorial E2E tests (>= 14 combinations; 16 implemented)."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from tests.fixtures import build_boundary_fixture, build_happy_path_fixture
from tests.helpers import (
    DOCS_DIR,
    EXCLUSION_REASONS_HIERARCHY,
    IBGE_UF_TO_REGION,
    LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS,
    LiveDBTestCase,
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
    run_export,
    run_pipeline,
    run_script,
)


class TestTier3BoundaryCombinations(LiveDBTestCase):
    """Tier 3 cross-feature read & export parity combinations on `build_boundary_fixture()`."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.fixture = build_boundary_fixture()
        cls.manifest = cls.fixture.write_to_dir(cls.raw_dir)
        p = run_pipeline(cls.db_cfg, cls.raw_dir, cls.exports_dir)
        if p.returncode != 0:
            raise AssertionError(f"Tier3 run_pipeline failed:\n{p.stdout}\n{p.stderr}")
        e = run_export(cls.db_cfg, cls.exports_dir)
        if e.returncode != 0:
            raise AssertionError(f"Tier3 export failed:\n{e.stdout}\n{e.stderr}")
        cls.conn = connect_test_db(cls.db_cfg)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "conn"):
            cls.conn.close()
        super().tearDownClass()

    def test_t3_01_multiseller_cross_state_vs_same_remote_state_in_modeling_view(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT order_id, is_multi_seller, is_interstate, distinct_seller_state_count, route_state_pair "
            "FROM gold.vw_orders_modeling_base "
            "WHERE order_id IN ('ord_ms_local_primary_remote_sec', 'ord_ms_same_remote_state');",
        )
        by_id = {r["order_id"]: r for r in rows}
        self.assertEqual(len(by_id), 2)

        a = by_id["ord_ms_local_primary_remote_sec"]
        self.assertTrue(a["is_multi_seller"])
        self.assertTrue(a["is_interstate"])
        self.assertEqual(a["distinct_seller_state_count"], 2)
        self.assertEqual(a["route_state_pair"], "MULTI->SP")

        b = by_id["ord_ms_same_remote_state"]
        self.assertTrue(b["is_multi_seller"])
        self.assertTrue(b["is_interstate"])
        self.assertEqual(b["distinct_seller_state_count"], 1)
        self.assertEqual(b["route_state_pair"], "RJ->SP")

    def test_t3_02_itemless_and_unapproved_reconciliation(self) -> None:
        a1 = query_one(
            self.conn,
            "SELECT exclusion_reason FROM silver.order_audit WHERE order_id = 'ord_excl_not_approved';",
        )
        self.assertEqual(a1["exclusion_reason"], "not_approved")

        f_itemless = query_one(
            self.conn,
            "SELECT exclusion_reason, primary_seller_key, primary_seller_id "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_excl_no_items_delivered';",
        )
        self.assertEqual(f_itemless["exclusion_reason"], "no_items")
        self.assertIsNone(f_itemless["primary_seller_key"])
        self.assertIsNone(f_itemless["primary_seller_id"])

        unapp = query_scalar(
            self.conn,
            "SELECT total_orders FROM gold.vw_monthly_delay_audit WHERE approval_year_month = 'UNAPPROVED';",
        )
        self.assertGreaterEqual(unapp, 2)

        rec_rows = query_all(self.conn, "SELECT * FROM gold.vw_layer_reconciliation;")
        self.assertTrue(all(r["status"] == "OK" for r in rec_rows))

    def test_t3_05_utf8_bom_untranslated_and_null_dims_across_layers(self) -> None:
        cat_pt = query_scalar(
            self.conn,
            "SELECT category_name_pt FROM gold.dim_product WHERE product_id = 'prod_float';",
        )
        self.assertEqual(cat_pt, "cama_mesa_banho")
        self.assertNotIn("\ufeff", cat_pt)

        prod_null = query_one(
            self.conn,
            "SELECT category_name_en, volume_cm3 FROM gold.dim_product WHERE product_id = 'prod_null_dims';",
        )
        self.assertEqual(prod_null["category_name_en"], "unknown")
        self.assertIsNone(prod_null["volume_cm3"])

        fact_null = query_one(
            self.conn,
            "SELECT primary_category_en, total_volume_cm3 FROM gold.fact_order_delivery "
            "WHERE order_id = 'ord_null_dims';",
        )
        self.assertEqual(fact_null["primary_category_en"], "unknown")
        self.assertEqual(Decimal(fact_null["total_volume_cm3"]), Decimal("0"))

    def test_t3_06_location_normalization_and_dim_location_dedup(self) -> None:
        loc_rows = query_all(
            self.conn,
            "SELECT location_key, region FROM gold.dim_location "
            "WHERE zip_code_prefix = '01001' AND city = 'sao paulo' AND state = 'SP';",
        )
        self.assertEqual(len(loc_rows), 1)
        loc_key = loc_rows[0]["location_key"]
        self.assertEqual(loc_rows[0]["region"], "SE")

        fact_row = query_one(
            self.conn,
            "SELECT customer_location_key, primary_seller_location_key "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_clean_carrier';",
        )
        self.assertEqual(fact_row["customer_location_key"], loc_key)
        self.assertEqual(fact_row["primary_seller_location_key"], loc_key)

    def test_t3_07_carrier_anomaly_non_exclusion_and_views(self) -> None:
        anom_ids = ["ord_anom_carrier_lt_app", "ord_anom_deliv_lt_carrier", "ord_anom_carrier_null"]
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.vw_orders_modeling_base WHERE order_id = ANY(%s);",
            (anom_ids,),
        )
        self.assertEqual(cnt, 3)

        audit_mar = query_one(
            self.conn,
            "SELECT carrier_anomaly_orders FROM gold.vw_monthly_delay_audit WHERE approval_year_month = '2018-03';",
        )
        self.assertGreaterEqual(audit_mar["carrier_anomaly_orders"], 3)

    def test_t3_08_nine_way_exclusion_completeness_and_monthly_audit_sum(self) -> None:
        reasons = {
            r["exclusion_reason"]
            for r in query_all(self.conn, "SELECT DISTINCT exclusion_reason FROM silver.order_audit;")
        }
        self.assertEqual(reasons, set(EXCLUSION_REASONS_HIERARCHY))

        silver_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM silver.orders;")
        audit_sum = query_scalar(self.conn, "SELECT SUM(total_orders) FROM gold.vw_monthly_delay_audit;")
        eval_sum = query_scalar(self.conn, "SELECT SUM(evaluable_orders) FROM gold.vw_monthly_delay_audit;")
        mod_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM gold.vw_orders_modeling_base;")
        self.assertEqual(audit_sum, silver_cnt)
        self.assertEqual(eval_sum, mod_cnt)

    def test_t3_09_multiseller_tie_break_and_sameday_ontime_in_modeling_view(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT order_id, primary_seller_id, is_late, delay_days "
            "FROM gold.vw_orders_modeling_base WHERE order_id IN ('ord_ms_tie', 'ord_nextday_late');",
        )
        by_id = {r["order_id"]: r for r in rows}
        self.assertEqual(by_id["ord_ms_tie"]["primary_seller_id"], "sel_tie_a")
        self.assertEqual(by_id["ord_ms_tie"]["is_late"], 0)
        self.assertEqual(by_id["ord_ms_tie"]["delay_days"], 0)
        self.assertEqual(by_id["ord_nextday_late"]["is_late"], 1)
        self.assertEqual(by_id["ord_nextday_late"]["delay_days"], 1)

    def test_t3_11_export_parquet_csv_parity_for_edge_values(self) -> None:
        df_pq, df_csv = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        for df in (df_pq, df_csv):
            row_pz = df[df["order_id"] == "ord_price_zero"].iloc[0]
            self.assertAlmostEqual(float(row_pz["freight_ratio"]), 0.0)

            row_df = df[df["order_id"] == "ord_ms_multi_df_zero_price"].iloc[0]
            self.assertEqual(row_df["route_state_pair"], "MULTI->DF")

            row_sd = df[df["order_id"] == "ord_sameday_ontime"].iloc[0]
            self.assertEqual(int(row_sd["delay_days"]), 0)
            self.assertEqual(int(row_sd["is_late"]), 0)

    def test_t3_13_silver_pk_fk_vs_gold_grain_no_fanout(self) -> None:
        items_agg = query_one(
            self.conn,
            "SELECT COUNT(*) AS cnt, SUM(price) AS p, SUM(freight_value) AS f "
            "FROM gold.fact_order_items WHERE order_id = 'ord_ms_tie';",
        )
        deliv_row = query_one(
            self.conn,
            "SELECT item_count, total_price, total_freight, seller_count "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_ms_tie';",
        )
        self.assertEqual(items_agg["cnt"], 3)
        self.assertEqual(deliv_row["item_count"], 3)
        self.assertEqual(deliv_row["seller_count"], 2)
        self.assertEqual(items_agg["p"], deliv_row["total_price"])
        self.assertEqual(items_agg["f"], deliv_row["total_freight"])

    def test_t3_14_all_27_ibge_ufs_propagate_to_modeling_base_customer_region(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT order_id, customer_state, customer_region FROM gold.vw_orders_modeling_base "
            "WHERE order_id LIKE %s;",
            ("ord_uf_%",),
        )
        self.assertEqual(len(rows), 27)
        for r in rows:
            self.assertEqual(r["customer_region"], IBGE_UF_TO_REGION[r["customer_state"]])

    def test_t3_15_impossible_seq_vs_zero_approval_delay_boundary(self) -> None:
        bad_ids = [
            "ord_excl_seq_app_before_purch",
            "ord_excl_seq_deliv_before_app",
            "ord_excl_seq_est_before_app",
        ]
        bad_mod_cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.vw_orders_modeling_base WHERE order_id = ANY(%s);",
            (bad_ids,),
        )
        self.assertEqual(bad_mod_cnt, 0)

        null_targets = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.fact_order_delivery "
            "WHERE order_id = ANY(%s) AND is_late IS NULL AND delay_days IS NULL;",
            (bad_ids,),
        )
        self.assertEqual(null_targets, 3)

        zp = query_one(
            self.conn,
            "SELECT approval_delay_hours, promised_days_from_approval "
            "FROM gold.vw_orders_modeling_base WHERE order_id = 'ord_zero_promised';",
        )
        self.assertEqual(zp["approval_delay_hours"], Decimal("0.00"))
        self.assertEqual(zp["promised_days_from_approval"], 0)

    def test_t3_16_exported_modeling_parquet_matches_data_dictionary_no_leakage(self) -> None:
        df_pq, _ = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        cols = set(df_pq.columns)
        for forbidden in LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS:
            self.assertNotIn(forbidden, cols)
        doc_lower = (DOCS_DIR / "data_dictionary.md").read_text(encoding="utf-8").lower()
        for expected_col in (
            "order_id",
            "order_approved_at",
            "order_delivered_customer_date",
            "promised_days_from_approval",
            "is_late",
            "delay_days",
        ):
            self.assertIn(expected_col, cols)
            self.assertIn(expected_col, doc_lower)


class TestTier3LifecycleAndFaultInjectionCombinations(unittest.TestCase):
    """Tier 3 stateful/mutating cross-feature combinations (T3-03, T3-04, T3-10, T3-12)."""

    db_cfg: dict

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.db_cfg = require_live_db()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "db_cfg"):
            try:
                drop_test_database(cls.db_cfg)
            except Exception:
                pass
        super().tearDownClass()

    def _setup_happy(self, tmp_path: Path) -> tuple[Path, Path]:
        create_or_reset_test_database(self.db_cfg)
        raw_dir = tmp_path / "raw"
        exports_dir = tmp_path / "exports"
        build_happy_path_fixture().write_to_dir(raw_dir)
        p = run_pipeline(self.db_cfg, raw_dir, exports_dir)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return raw_dir, exports_dir

    def test_t3_03_idempotent_double_run_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir, exports_dir = self._setup_happy(Path(tmp))
            with connect_test_db(self.db_cfg) as conn:
                s1 = query_scalar(conn, "SELECT COUNT(*) FROM silver.orders;")
                g1 = query_scalar(conn, "SELECT COUNT(*) FROM gold.fact_order_delivery;")
                sha1 = query_all(
                    conn, "SELECT table_name, file_sha256 FROM bronze.ingestion_log ORDER BY table_name;"
                )

            p2 = run_pipeline(self.db_cfg, raw_dir, exports_dir)
            self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)

            with connect_test_db(self.db_cfg) as conn:
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM silver.orders;"), s1)
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM gold.fact_order_delivery;"), g1)
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM bronze.ingestion_log;"), 12)
                sha2 = query_all(
                    conn,
                    "SELECT DISTINCT table_name, file_sha256 FROM bronze.ingestion_log ORDER BY table_name;",
                )
                self.assertEqual(sha1, sha2)

    def test_t3_04_negative_dq_fault_injection_across_5_corrupted_states(self) -> None:
        import psycopg  # noqa: PLC0415

        faults = [
            "missing_fact_item",
            "corrupt_is_late",
            "duplicate_fact_delivery_pk",
            "invalid_null_on_evaluable",
            "non_null_target_on_excluded",
        ]
        for fault in faults:
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                create_or_reset_test_database(self.db_cfg)
                raw_dir = Path(tmp) / "raw"
                exports_dir = Path(tmp) / "exports"
                fb = build_happy_path_fixture()
                # Include 1 excluded order so non_null_target_on_excluded can be tested
                fb.add_order(
                    "ord_hp_excl",
                    "cust_hp_1",
                    "canceled",
                    "2018-02-12 10:00:00",
                    "",
                    "",
                    "",
                    "2018-02-20 00:00:00",
                )
                fb.write_to_dir(raw_dir)
                p = run_pipeline(self.db_cfg, raw_dir, exports_dir)
                self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

                with connect_test_db(self.db_cfg) as conn:
                    if fault == "missing_fact_item":
                        conn.execute("DELETE FROM gold.fact_order_items WHERE order_id = 'ord_hp_1';")
                        conn.commit()
                        status = query_scalar(
                            conn,
                            "SELECT status FROM gold.vw_layer_reconciliation "
                            "WHERE metric_name = 'order_item_count';",
                        )
                        self.assertEqual(status, "MISMATCH")
                    elif fault == "corrupt_is_late":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET is_late = 0 WHERE order_id = 'ord_hp_2';"
                        )
                    elif fault == "duplicate_fact_delivery_pk":
                        pk_name = query_scalar(
                            conn,
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid = 'gold.fact_order_delivery'::regclass AND contype = 'p';",
                        )
                        conn.execute(f"ALTER TABLE gold.fact_order_delivery DROP CONSTRAINT {pk_name};")
                        conn.execute(
                            "INSERT INTO gold.fact_order_delivery "
                            "SELECT * FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_1';"
                        )
                    elif fault == "invalid_null_on_evaluable":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET total_price = NULL WHERE order_id = 'ord_hp_1';"
                        )
                    elif fault == "non_null_target_on_excluded":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET is_late = 1 WHERE order_id = 'ord_hp_excl';"
                        )
                    conn.commit()
                    with self.assertRaises(psycopg.errors.RaiseException):
                        execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t3_10_env_override_precedence_over_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            create_or_reset_test_database(self.db_cfg)
            raw_dir = tmp_path / "raw"
            exports_dir = tmp_path / "exports"
            fake_cwd = tmp_path / "cwd"
            fake_cwd.mkdir(parents=True)
            build_happy_path_fixture().write_to_dir(raw_dir)
            # Dummy .env in cwd that MUST be overridden by process env vars
            (fake_cwd / ".env").write_text(
                "PGDATABASE=nonexistent_dotenv_db\n"
                "POSTGRES_DB=nonexistent_dotenv_db\n"
                "DATA_RAW_DIR=/nonexistent/raw_dir\n"
                "DATA_EXPORTS_DIR=/nonexistent/exports_dir\n",
                encoding="utf-8",
            )
            env = build_isolated_env(db_cfg=self.db_cfg, raw_dir=raw_dir, exports_dir=exports_dir)
            p_run = run_script("scripts/run_pipeline.py", env=env, cwd=fake_cwd)
            self.assertEqual(p_run.returncode, 0, p_run.stderr + p_run.stdout)
            p_exp = run_script("scripts/export_gold_handoff.py", env=env, cwd=fake_cwd)
            self.assertEqual(p_exp.returncode, 0, p_exp.stderr + p_exp.stdout)
            self.assertTrue((exports_dir / "vw_orders_modeling_base.parquet").is_file())

    def test_t3_12_raw_csv_mutation_and_reload_refreshes_all_layers_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            create_or_reset_test_database(self.db_cfg)
            raw_dir = tmp_path / "raw"
            exports_dir = tmp_path / "exports"

            fb = build_happy_path_fixture()
            fb.write_to_dir(raw_dir)
            self.assertEqual(run_pipeline(self.db_cfg, raw_dir, exports_dir).returncode, 0)
            self.assertEqual(run_export(self.db_cfg, exports_dir).returncode, 0)

            # Mutate raw CSVs: add 1 new order + 1 item
            fb.add_order(
                "ord_hp_new",
                "cust_hp_1",
                "delivered",
                "2018-02-15 10:00:00",
                "2018-02-15 11:00:00",
                "2018-02-16 10:00:00",
                "2018-02-19 10:00:00",
                "2018-02-22 00:00:00",
            )
            fb.add_order_item("ord_hp_new", 1, "prod_hp_1", "sel_hp_1", "2018-02-17 11:00:00", "45.00", "9.00")
            fb.write_to_dir(raw_dir)
            new_orders_sha = compute_sha256_bytes(raw_dir / "olist_orders_dataset.csv")

            self.assertEqual(run_pipeline(self.db_cfg, raw_dir, exports_dir).returncode, 0)
            self.assertEqual(run_export(self.db_cfg, exports_dir).returncode, 0)

            with connect_test_db(self.db_cfg) as conn:
                self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM gold.fact_order_delivery;"), 6)
                rec_ok = query_all(
                    conn, "SELECT status FROM gold.vw_layer_reconciliation WHERE status <> 'OK';"
                )
                self.assertEqual(rec_ok, [])

            df_mod, _ = read_parquet_and_csv(exports_dir, "vw_orders_modeling_base")
            self.assertEqual(len(df_mod), 6)
            df_log, _ = read_parquet_and_csv(exports_dir, "bronze_ingestion_log")
            latest_orders = (
                df_log[df_log["table_name"].isin(["bronze.orders", "orders"])]
                .sort_values("log_id")
                .iloc[-1]
            )
            self.assertEqual(int(latest_orders["row_count"]), 6)
            self.assertEqual(latest_orders["file_sha256"], new_orders_sha)
