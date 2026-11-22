"""Tier 4: Realistic end-to-end workloads & conditional real-Olist acceptance (7 scenarios)."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from tests.fixtures import build_workload_fixture
from tests.helpers import (
    DOCS_DIR,
    EXPORT_BASENAMES,
    IBGE_UF_TO_REGION,
    LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS,
    LiveDBTestCase,
    REAL_TEST_DB_NAME,
    REPO_ROOT,
    SQL_DIR,
    create_or_reset_test_database,
    drop_test_database,
    connect_test_db,
    execute_sql_file,
    query_all,
    query_one,
    query_scalar,
    read_parquet_and_csv,
    require_live_db,
    require_real_olist,
    run_export,
    run_pipeline,
)


class TestTier4SyntheticWorkloads(LiveDBTestCase):
    """Tier 4 Scenarios T4-01..T4-05 and T4-07 on `build_workload_fixture()`."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.fixture = build_workload_fixture()
        cls.manifest = cls.fixture.write_to_dir(cls.raw_dir)
        p = run_pipeline(cls.db_cfg, cls.raw_dir, cls.exports_dir)
        if p.returncode != 0:
            raise AssertionError(f"Tier4 run_pipeline failed:\n{p.stdout}\n{p.stderr}")
        e = run_export(cls.db_cfg, cls.exports_dir)
        if e.returncode != 0:
            raise AssertionError(f"Tier4 export failed:\n{e.stdout}\n{e.stderr}")
        cls.conn = connect_test_db(cls.db_cfg)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "conn"):
            cls.conn.close()
        super().tearDownClass()

    def test_t4_01_multimonth_brazilian_cohort_covers_all_5_ibge_regions(self) -> None:
        regions_dim = {
            r["region"] for r in query_all(self.conn, "SELECT DISTINCT region FROM gold.dim_location;")
        }
        self.assertEqual(regions_dim, {"N", "NE", "CO", "SE", "S"})

        regions_mod = {
            r["customer_region"]
            for r in query_all(self.conn, "SELECT DISTINCT customer_region FROM gold.vw_orders_modeling_base;")
        }
        self.assertEqual(regions_mod, {"N", "NE", "CO", "SE", "S"})

        # Verify expected order counts (32 cohort + 2 ties + 5 excluded = 39 total)
        self.assertEqual(query_scalar(self.conn, "SELECT COUNT(*) FROM gold.fact_order_delivery;"), 39)
        self.assertEqual(query_scalar(self.conn, "SELECT COUNT(*) FROM gold.vw_orders_modeling_base;"), 34)

    def test_t4_02_point_in_time_modeling_handoff_simulation(self) -> None:
        rows = query_all(self.conn, "SELECT * FROM gold.vw_orders_modeling_base;")
        self.assertEqual(len(rows), 34)
        cols = set(rows[0].keys())
        for forbidden in LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS:
            self.assertNotIn(forbidden, cols)

        # Strict chronological ordering + deterministic tie-break
        sort_keys = [(r["order_approved_at"], r["order_id"]) for r in rows]
        self.assertEqual(sort_keys, sorted(sort_keys))
        tie_ids = [r["order_id"] for r in rows if r["order_id"].startswith("ord_w_tie_")]
        self.assertEqual(tie_ids, ["ord_w_tie_01", "ord_w_tie_02"])

        # Point-in-time historical seller delay simulation (zero future leakage)
        known_deliveries: list[dict] = []
        for current in rows:
            cutoff = current["order_approved_at"]
            # Only deliveries finalized on or before current approval timestamp are visible
            known_prior = [
                r for r in rows if r["order_delivered_customer_date"] <= cutoff and r["order_id"] != current["order_id"]
            ]
            for prior in known_prior:
                self.assertLessEqual(prior["order_approved_at"], cutoff)
                self.assertLessEqual(prior["order_delivered_customer_date"], cutoff)
            known_deliveries.append(
                {
                    "order_id": current["order_id"],
                    "prior_known_count": len(known_prior),
                    "promised_days": current["promised_days_from_approval"],
                }
            )
        self.assertEqual(known_deliveries[0]["prior_known_count"], 0)
        self.assertGreater(known_deliveries[-1]["prior_known_count"], 20)

    def test_t4_03_monthly_delay_and_exclusion_audit_cohort(self) -> None:
        rows = query_all(self.conn, "SELECT * FROM gold.vw_monthly_delay_audit;")
        by_ym = {r["approval_year_month"]: r for r in rows}
        self.assertIn("UNAPPROVED", by_ym)
        self.assertEqual(sum(r["total_orders"] for r in rows), 39)
        self.assertEqual(sum(r["evaluable_orders"] for r in rows), 34)
        self.assertEqual(sum(r["excluded_orders"] for r in rows), 5)
        self.assertGreater(sum(r["carrier_anomaly_orders"] for r in rows), 0)

        for r in rows:
            self.assertEqual(r["total_orders"], r["evaluable_orders"] + r["excluded_orders"])
            self.assertGreaterEqual(r["approved_orders"], r["evaluable_orders"])
            if r["evaluable_orders"] > 0:
                expected_rate = round(r["late_orders"] / r["evaluable_orders"], 4)
                self.assertAlmostEqual(float(r["delay_rate"]), expected_rate, places=3)

    def test_t4_04_end_to_end_financial_and_count_reconciliation(self) -> None:
        rec_rows = query_all(self.conn, "SELECT * FROM gold.vw_layer_reconciliation;")
        self.assertGreaterEqual(len(rec_rows), 4)
        for r in rec_rows:
            self.assertEqual(r["status"], "OK", f"Reconciliation failed on {r}")
            self.assertEqual(Decimal(r["diff_bronze_silver"]), Decimal("0"))
            self.assertEqual(Decimal(r["diff_silver_gold"]), Decimal("0"))
            self.assertEqual(Decimal(r["diff_bronze_gold"]), Decimal("0"))

        # Independent cross-check between bronze.order_items and gold.fact_order_delivery
        bronze_totals = query_one(
            self.conn,
            "SELECT SUM(price::NUMERIC(10,2)) AS p, SUM(freight_value::NUMERIC(10,2)) AS f "
            "FROM bronze.order_items;",
        )
        delivery_totals = query_one(
            self.conn,
            "SELECT SUM(total_price) AS p, SUM(total_freight) AS f FROM gold.fact_order_delivery;",
        )
        self.assertEqual(bronze_totals["p"], delivery_totals["p"])
        self.assertEqual(bronze_totals["f"], delivery_totals["f"])

    def test_t4_05_team10_export_handoff_parquet_csv_parity(self) -> None:
        import pandas as pd  # noqa: PLC0415

        expected_queries = {
            "vw_orders_modeling_base": "SELECT * FROM gold.vw_orders_modeling_base;",
            "vw_monthly_delay_audit": "SELECT * FROM gold.vw_monthly_delay_audit;",
            "vw_layer_reconciliation": "SELECT * FROM gold.vw_layer_reconciliation;",
            "bronze_ingestion_log": "SELECT * FROM bronze.ingestion_log ORDER BY log_id;",
        }
        for base, sql in expected_queries.items():
            db_rows = query_all(self.conn, sql)
            df_pq, df_csv = read_parquet_and_csv(self.exports_dir, base)
            self.assertEqual(len(df_pq), len(db_rows), f"Parquet row count mismatch for {base}")
            self.assertEqual(len(df_csv), len(db_rows), f"CSV row count mismatch for {base}")
            self.assertEqual(list(df_pq.columns), list(df_csv.columns))
            if base == "vw_orders_modeling_base":
                self.assertEqual(list(df_pq["order_id"]), [r["order_id"] for r in db_rows])
                self.assertTrue(pd.api.types.is_numeric_dtype(df_pq["is_late"]))

    def test_t4_07_documentation_parity_against_live_dw_schema(self) -> None:
        doc_lower = (DOCS_DIR / "data_dictionary.md").read_text(encoding="utf-8").lower()
        readme_lower = (REPO_ROOT / "README.md").read_text(encoding="utf-8").lower()
        relations = query_all(
            self.conn,
            "SELECT table_schema || '.' || table_name AS fqname "
            "FROM information_schema.tables "
            "WHERE table_schema IN ('bronze', 'silver', 'gold');",
        )
        for r in relations:
            self.assertIn(
                r["fqname"],
                doc_lower,
                f"Live DW relation {r['fqname']} missing from docs/data_dictionary.md",
            )
        for base in EXPORT_BASENAMES:
            self.assertIn(base, doc_lower)
            self.assertIn(base, readme_lower)


class TestTier4RealOlistAcceptance(unittest.TestCase):
    """Scenario T4-06: Conditional full acceptance validation against real `data/raw/*.csv`."""

    def test_t4_06_real_olist_full_acceptance_when_available(self) -> None:
        real_raw_dir = require_real_olist()
        db_cfg = require_live_db(REAL_TEST_DB_NAME)
        create_or_reset_test_database(db_cfg)
        try:
            with tempfile.TemporaryDirectory(prefix="olist_real_exports_") as tmp_exp:
                exports_dir = Path(tmp_exp)
                p = run_pipeline(db_cfg, real_raw_dir, exports_dir, timeout=600)
                self.assertEqual(p.returncode, 0, f"Real Olist run_pipeline failed:\n{p.stdout}\n{p.stderr}")

                e = run_export(db_cfg, exports_dir, timeout=180)
                self.assertEqual(e.returncode, 0, f"Real Olist export failed:\n{e.stdout}\n{e.stderr}")

                with connect_test_db(db_cfg) as conn:
                    execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

                    rec_rows = query_all(conn, "SELECT * FROM gold.vw_layer_reconciliation;")
                    for r in rec_rows:
                        self.assertEqual(r["status"], "OK")
                        self.assertEqual(Decimal(r["diff_bronze_silver"]), Decimal("0"))
                        self.assertEqual(Decimal(r["diff_silver_gold"]), Decimal("0"))
                        self.assertEqual(Decimal(r["diff_bronze_gold"]), Decimal("0"))

                    audit_rows = query_all(conn, "SELECT * FROM gold.vw_monthly_delay_audit;")
                    total_orders = sum(r["total_orders"] for r in audit_rows)
                    evaluable_orders = sum(r["evaluable_orders"] for r in audit_rows)
                    late_orders = sum(r["late_orders"] for r in audit_rows)
                    carrier_anom = sum(r["carrier_anomaly_orders"] for r in audit_rows)

                    self.assertGreaterEqual(total_orders, 99000)
                    self.assertGreater(evaluable_orders, 95000)
                    self.assertGreater(carrier_anom, 0)
                    self.assertIn("UNAPPROVED", {r["approval_year_month"] for r in audit_rows})

                    global_delay_rate = late_orders / evaluable_orders
                    self.assertGreater(global_delay_rate, 0.03)
                    self.assertLess(global_delay_rate, 0.20)

                    regions = {
                        r["region"] for r in query_all(conn, "SELECT DISTINCT region FROM gold.dim_location;")
                    }
                    self.assertEqual(regions, {"N", "NE", "CO", "SE", "S"})

                for base in EXPORT_BASENAMES:
                    df_pq, df_csv = read_parquet_and_csv(exports_dir, base)
                    self.assertEqual(len(df_pq), len(df_csv))
                    self.assertGreater(len(df_pq), 0)
        finally:
            try:
                drop_test_database(db_cfg)
            except Exception:
                pass
