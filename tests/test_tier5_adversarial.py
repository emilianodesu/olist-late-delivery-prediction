"""Tier 5: White-box adversarial tests covering SQL, DQ, docs parity, and all 4 Python scripts.

Offline tests (`TestTier5*`) run unconditionally in `auto` mode using isolated temp dirs,
mocked `psycopg`/`pyarrow`/`kaggle` shims, and static AST/regex parity checks.
Live-DB tests (`TestTier5LiveDB*`) inherit from `LiveDBTestCase` (requiring `olist_dw_test`
only) so `auto` mode skips cleanly when Docker is down and `RUN_LIVE_DB_TESTS=1` executes
all adversarial SQL/DQ/script/export checks against PostgreSQL 16.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests.fixtures import OlistFixtureBuilder, build_happy_path_fixture
from tests.helpers import (
    DOCS_DIR,
    EXCLUSION_REASONS_HIERARCHY,
    IBGE_UF_TO_REGION,
    LiveDBTestCase,
    REPO_ROOT,
    REQUIRED_RAW_CSVS,
    SCRIPTS_DIR,
    SQL_DIR,
    TEST_DB_NAME,
    build_isolated_env,
    connect_test_db,
    create_or_reset_test_database,
    execute_sql_file,
    query_all,
    query_one,
    query_scalar,
    resolve_db_config,
    run_download_with_mock_kaggle,
    run_export,
    run_load_bronze,
    run_pipeline,
    run_script,
)


def _strip_sql_comments(sql_text: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql_text, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", no_block)


def _normalize_pg_type(raw_type: str) -> str:
    t = re.sub(r"\s+", " ", raw_type.strip().upper())
    t = re.sub(r"\s*\(\s*", "(", t)
    t = re.sub(r"\s*,\s*", ", ", t)
    t = re.sub(r"\s*\)", ")", t)
    return t


def _parse_ddl_tables(sql_text: str) -> dict[str, list[tuple[str, str]]]:
    """Parse `CREATE TABLE [IF NOT EXISTS] schema.table (...)` column lists from DDL."""
    cleaned = _strip_sql_comments(sql_text)
    tables: dict[str, list[tuple[str, str]]] = {}
    create_re = re.compile(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_]+\.[a-z_]+)\s*\(",
        flags=re.IGNORECASE,
    )
    for m in create_re.finditer(cleaned):
        fqname = m.group(1).lower()
        start = m.end()
        depth = 1
        i = start
        in_quote = False
        while i < len(cleaned) and depth > 0:
            ch = cleaned[i]
            if in_quote:
                if ch == "'":
                    if i + 1 < len(cleaned) and cleaned[i + 1] == "'":
                        i += 2
                        continue
                    in_quote = False
            elif ch == "'":
                in_quote = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = cleaned[start:i]

        # Split top-level comma items
        items: list[str] = []
        item_depth = 0
        item_quote = False
        item_start = 0
        j = 0
        while j < len(body):
            ch = body[j]
            if item_quote:
                if ch == "'":
                    if j + 1 < len(body) and body[j + 1] == "'":
                        j += 2
                        continue
                    item_quote = False
            elif ch == "'":
                item_quote = True
            elif ch == "(":
                item_depth += 1
            elif ch == ")":
                item_depth = max(0, item_depth - 1)
            elif ch == "," and item_depth == 0:
                items.append(body[item_start:j].strip())
                item_start = j + 1
            j += 1
        tail = body[item_start:].strip()
        if tail:
            items.append(tail)

        cols: list[tuple[str, str]] = []
        type_re = re.compile(
            r"^([a-z_][a-z0-9_]*)\s+("
            r"(?:BIGSERIAL|SERIAL|BIGINT|INTEGER|INT|SMALLINT|TEXT|BOOLEAN|TIMESTAMPTZ|TIMESTAMP|DATE)\b|"
            r"(?:NUMERIC|VARCHAR|CHAR)\s*\([^)]+\)"
            r")",
            flags=re.IGNORECASE,
        )
        for item in items:
            upper = item.upper().lstrip()
            if upper.startswith(("CONSTRAINT ", "PRIMARY KEY", "FOREIGN KEY", "UNIQUE ", "CHECK ")):
                continue
            tm = type_re.match(item.strip())
            if not tm:
                raise AssertionError(f"Could not parse DDL column definition in {fqname}: {item!r}")
            cols.append((tm.group(1).lower(), _normalize_pg_type(tm.group(2))))
        tables[fqname] = cols
    return tables


def _parse_data_dictionary_tables(doc_text: str) -> dict[str, list[tuple[str, str]]]:
    """Parse table schema markdown tables from `docs/data_dictionary.md`."""
    tables: dict[str, list[tuple[str, str]]] = {}
    heading_re = re.compile(r"^#{3,4}\s+(?:[\d.]+\s+)?`((?:bronze|silver|gold)\.[a-z_]+)`\s*$")
    row_re = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|")
    current_table: str | None = None
    in_table = False

    for line in doc_text.splitlines():
        hm = heading_re.match(line.strip())
        if hm:
            current_table = hm.group(1).lower()
            tables[current_table] = []
            in_table = False
            continue
        if line.startswith("## ") or line.startswith("---"):
            current_table = None
            in_table = False
            continue
        if current_table is not None:
            if line.strip().startswith("| Columna | Tipo PostgreSQL |"):
                in_table = True
                continue
            if in_table:
                if line.strip().startswith("|---"):
                    continue
                rm = row_re.match(line.strip())
                if rm:
                    tables[current_table].append(
                        (rm.group(1).lower(), _normalize_pg_type(rm.group(2)))
                    )
                elif not line.strip().startswith("|"):
                    in_table = False
    return tables


def _extract_view_columns_from_sql(views_sql: str, view_fqname: str) -> list[str]:
    """Extract output column names in order from `CREATE OR REPLACE VIEW <name> AS ...`."""
    cleaned = _strip_sql_comments(views_sql)
    m = re.search(
        rf"CREATE\s+OR\s+REPLACE\s+VIEW\s+{re.escape(view_fqname)}\s+AS\s*(.*?);",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not m:
        raise AssertionError(f"View {view_fqname} not found")
    body = m.group(1).strip()

    # Locate top-level SELECT ... FROM (skipping leading WITH ... CTEs if any)
    depth = 0
    in_quote = False
    i = 0
    sel_end: int | None = None
    from_start: int | None = None
    while i < len(body):
        ch = body[i]
        if in_quote:
            if ch == "'":
                if i + 1 < len(body) and body[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            prev_word = i > 0 and (body[i - 1].isalnum() or body[i - 1] == "_")
            if not prev_word:
                if sel_end is None:
                    sm = re.match(r"SELECT\b", body[i:], flags=re.IGNORECASE)
                    if sm:
                        sel_end = i + sm.end()
                        i = sel_end
                        continue
                else:
                    fm = re.match(r"FROM\b", body[i:], flags=re.IGNORECASE)
                    if fm:
                        from_start = i
                        break
        i += 1
    if sel_end is None or from_start is None:
        raise AssertionError(f"Failed to parse top-level SELECT/FROM for {view_fqname}")

    proj = body[sel_end:from_start]
    items: list[str] = []
    depth = 0
    in_quote = False
    start = 0
    j = 0
    while j < len(proj):
        ch = proj[j]
        if in_quote:
            if ch == "'":
                if j + 1 < len(proj) and proj[j + 1] == "'":
                    j += 2
                    continue
                in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            items.append(proj[start:j].strip())
            start = j + 1
        j += 1
    if proj[start:].strip():
        items.append(proj[start:].strip())

    col_names: list[str] = []
    for item in items:
        as_m = re.search(r"\bAS\s+([a-z_][a-z0-9_]*)\s*$", item, flags=re.IGNORECASE)
        if as_m:
            col_names.append(as_m.group(1).lower())
        else:
            col_names.append(item.split(".")[-1].strip().lower())
    return col_names


class TestTier5DocAndSQLParityContracts(unittest.TestCase):
    """Offline white-box checks for DDL-to-docs parity, view columns, DQ clauses, and README."""

    def test_t5_01_all_19_base_tables_match_data_dictionary_1_to_1(self) -> None:
        ddl_tables: dict[str, list[tuple[str, str]]] = {}
        for rel_path in (
            SQL_DIR / "01_bronze" / "01_ddl_bronze.sql",
            SQL_DIR / "02_silver" / "01_ddl_silver.sql",
            SQL_DIR / "03_gold" / "01_ddl_gold.sql",
        ):
            ddl_tables.update(_parse_ddl_tables(rel_path.read_text(encoding="utf-8")))

        doc_text = (DOCS_DIR / "data_dictionary.md").read_text(encoding="utf-8")
        doc_tables = _parse_data_dictionary_tables(doc_text)

        self.assertEqual(len(ddl_tables), 19, f"Expected 19 DDL tables, got {sorted(ddl_tables)}")
        self.assertEqual(set(ddl_tables.keys()), set(doc_tables.keys()))
        for table_name, ddl_cols in ddl_tables.items():
            with self.subTest(table=table_name):
                self.assertEqual(
                    doc_tables[table_name],
                    ddl_cols,
                    f"Schema mismatch between DDL and data_dictionary.md for {table_name}",
                )

    def test_t5_02_all_3_gold_views_and_7_metrics_match_data_dictionary(self) -> None:
        views_sql = (SQL_DIR / "03_gold" / "03_views_handoff.sql").read_text(encoding="utf-8")
        doc_text = (DOCS_DIR / "data_dictionary.md").read_text(encoding="utf-8")

        expected_counts = {
            "gold.vw_orders_modeling_base": 30,
            "gold.vw_monthly_delay_audit": 18,
            "gold.vw_layer_reconciliation": 8,
        }
        for view_name, expected_len in expected_counts.items():
            sql_cols = _extract_view_columns_from_sql(views_sql, view_name)
            self.assertEqual(len(sql_cols), expected_len, f"{view_name}: {sql_cols}")

            # Extract `- **Columnas:** ...` single line under the view heading in data_dictionary.md
            sec_m = re.search(
                rf"###\s+5\.\d+\s+`{re.escape(view_name)}`.*?\*\*Columnas:\*\*\s*([^\n]+)",
                doc_text,
                flags=re.DOTALL,
            )
            self.assertIsNotNone(sec_m, f"Missing Columnas line in data_dictionary.md for {view_name}")
            doc_cols = [c.lower() for c in re.findall(r"`([a-z_][a-z0-9_]*)`", sec_m.group(1))]
            self.assertEqual(doc_cols, sql_cols, f"Column mismatch for {view_name}")

        expected_metrics = [
            "order_count",
            "order_item_count",
            "total_item_price",
            "total_freight_value",
            "delivery_item_count",
            "delivery_total_price",
            "delivery_total_freight",
        ]
        for metric in expected_metrics:
            self.assertIn(f"'{metric}'", views_sql)
            self.assertIn(f"`{metric}`", doc_text)

    def test_t5_03_silver_ddl_purchase_ts_not_null_zip_guard_and_docs_truncate_parity(self) -> None:
        silver_ddl = _strip_sql_comments(
            (SQL_DIR / "02_silver" / "01_ddl_silver.sql").read_text(encoding="utf-8")
        )
        self.assertRegex(
            silver_ddl,
            r"order_purchase_timestamp\s+TIMESTAMP\s+NOT\s+NULL",
            "silver.orders.order_purchase_timestamp must be NOT NULL",
        )

        silver_load = _strip_sql_comments(
            (SQL_DIR / "02_silver" / "02_load_silver.sql").read_text(encoding="utf-8")
        )
        self.assertNotIn("RESTART IDENTITY", silver_load.upper())
        # Must guard char_length(...) <= 5 before LPAD so >5-char zip prefixes are not silently truncated
        self.assertRegex(
            silver_load,
            r"char_length\s*\(\s*TRIM\s*\(\s*customer_zip_code_prefix\s*\)\s*\)\s*<=\s*5\s+THEN\s+LPAD",
        )
        self.assertRegex(
            silver_load,
            r"char_length\s*\(\s*TRIM\s*\(\s*seller_zip_code_prefix\s*\)\s*\)\s*<=\s*5\s+THEN\s+LPAD",
        )

        doc_text = (DOCS_DIR / "data_dictionary.md").read_text(encoding="utf-8")
        self.assertIn("TRUNCATE TABLE ... CASCADE", doc_text)
        self.assertNotIn("02_load_silver.sql` mediante `TRUNCATE ... RESTART IDENTITY CASCADE`", doc_text)
        self.assertRegex(
            doc_text,
            r"\|\s*`order_purchase_timestamp`\s*\|\s*`TIMESTAMP`\s*\|\s*`NOT NULL`\s*\|",
        )

    def test_t5_04_dq_checks_covers_bronze_dim_parity_derived_metrics_and_monthly_excl_sum(self) -> None:
        dq_sql = _strip_sql_comments(
            (SQL_DIR / "04_quality" / "01_dq_checks.sql").read_text(encoding="utf-8")
        ).lower()
        for rel in (
            "bronze.customers",
            "silver.customers",
            "bronze.products",
            "bronze.sellers",
            "total_order_value",
            "freight_ratio",
            "approved_orders < evaluable_orders",
            "total_orders < approved_orders",
        ):
            self.assertIn(rel, dq_sql, f"01_dq_checks.sql missing hardened check: {rel}")

        for reason in EXCLUSION_REASONS_HIERARCHY:
            if reason != "evaluable":
                self.assertIn(f"excl_{reason}", dq_sql)

    def test_t5_05_readme_tree_spacing_and_all_cli_flags_documented(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("export_gold_handoff.py #", readme)
        self.assertNotIn("export_gold_handoff.py#", readme)
        for flag in ("--verify-only", "--skip-existing", "--force", "--raw-dir", "--skip-dq", "--exports-dir"):
            self.assertIn(flag, readme, f"README.md missing CLI flag {flag}")


class TestTier5DownloadScriptAdversarial(unittest.TestCase):
    """Offline adversarial & CLI branch tests for `scripts/download_olist.py`."""

    def test_t5_06_kaggle_json_rejects_non_string_scalars_and_malformed_json(self) -> None:
        from scripts import download_olist  # noqa: PLC0415

        bad_payloads = [
            '{"username": null, "key": null}',
            '{"username": "valid_user", "key": null}',
            '{"username": false, "key": false}',
            '{"username": 123, "key": 456}',
            '{"username": ["u"], "key": ["k"]}',
            '["not", "a", "dict"]',
            "{bad json",
            '{"username": "   ", "key": "k"}',
        ]
        for idx, payload in enumerate(bad_payloads):
            with self.subTest(idx=idx, payload=payload), tempfile.TemporaryDirectory(prefix="t5_kj_") as tmp:
                tmp_path = Path(tmp)
                home_dir = tmp_path / "home"
                raw_dir = tmp_path / "raw"
                cwd_dir = tmp_path / "cwd"
                (home_dir / ".kaggle").mkdir(parents=True, exist_ok=True)
                cwd_dir.mkdir(parents=True, exist_ok=True)

                kj_path = home_dir / ".kaggle" / "kaggle.json"
                kj_path.write_text(payload, encoding="utf-8")
                self.assertFalse(download_olist._read_valid_kaggle_json(kj_path))

                proc = run_download_with_mock_kaggle(
                    raw_dir=raw_dir,
                    home_dir=home_dir,
                    mock_kaggle_pkg=True,
                    cwd=cwd_dir,
                )
                self.assertNotEqual(proc.returncode, 0, f"Payload {payload!r} unexpectedly succeeded")
                self.assertIn("no valid kaggle credentials", proc.stderr.lower())

    def test_t5_07_load_environment_loads_repo_dotenv_from_foreign_cwd_with_precedence(self) -> None:
        from scripts import download_olist  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="t5_env_") as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            fake_cwd = tmp_path / "foreign_cwd"
            fake_repo.mkdir()
            fake_cwd.mkdir()
            (fake_repo / ".env").write_text(
                "T5_DL_ONLY_REPO=from_repo\nT5_DL_BOTH=from_repo\nT5_DL_PROC=from_repo\n",
                encoding="utf-8",
            )
            (fake_cwd / ".env").write_text(
                "T5_DL_BOTH=from_cwd\nT5_DL_PROC=from_cwd\n",
                encoding="utf-8",
            )

            orig_cwd = Path.cwd()
            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("T5_DL_ONLY_REPO", "T5_DL_BOTH", "T5_DL_PROC")
            }
            clean_env["T5_DL_PROC"] = "from_process"
            try:
                os.chdir(fake_cwd)
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(download_olist, "REPO_ROOT", fake_repo),
                ):
                    download_olist.load_environment()
                    self.assertEqual(os.environ.get("T5_DL_ONLY_REPO"), "from_repo")
                    self.assertEqual(os.environ.get("T5_DL_BOTH"), "from_cwd")
                    self.assertEqual(os.environ.get("T5_DL_PROC"), "from_process")
            finally:
                os.chdir(orig_cwd)

    def test_t5_08_resolve_raw_dir_strips_whitespace_cli_and_env(self) -> None:
        from scripts import download_olist  # noqa: PLC0415

        with mock.patch.dict(os.environ, {"DATA_RAW_DIR": "   "}, clear=False):
            resolved = download_olist.resolve_raw_dir("   ")
            self.assertEqual(resolved, (download_olist.REPO_ROOT / "data" / "raw").resolve())

        with tempfile.TemporaryDirectory(prefix="t5_rawdir_") as tmp:
            target = (Path(tmp) / "custom").resolve()
            resolved_cli = download_olist.resolve_raw_dir(f"  {target}  ")
            self.assertEqual(resolved_cli, target)

            # Subprocess CLI verification: --verify-only --raw-dir "   " falls back to DATA_RAW_DIR
            home_dir = Path(tmp) / "home"
            home_dir.mkdir()
            raw_dir = Path(tmp) / "raw_from_env"
            fb = build_happy_path_fixture()
            fb.write_to_dir(raw_dir)
            proc = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                mock_kaggle_pkg=False,
                cli_args=["--verify-only", "--raw-dir", "   "],
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(str(raw_dir.resolve()), proc.stdout)

    def test_t5_09_cli_flags_verify_only_skip_existing_force_raw_dir_and_fail_download(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t5_dl_flags_") as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            raw_dir = tmp_path / "raw"
            cli_raw_dir = tmp_path / "cli_raw"
            home_dir.mkdir()

            # 1. --verify-only fails on header-only CSV & invalid UTF-8 CSV
            fb = build_happy_path_fixture()
            fb.write_to_dir(raw_dir)
            (raw_dir / "olist_orders_dataset.csv").write_text(
                "order_id,customer_id\n", encoding="utf-8"
            )
            proc_hdr = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                mock_kaggle_pkg=False,
                cli_args=["--verify-only"],
            )
            self.assertNotEqual(proc_hdr.returncode, 0)
            self.assertIn("header only", proc_hdr.stdout.lower())

            (raw_dir / "olist_orders_dataset.csv").write_bytes(b"\xff\xfe\x00\x00")
            proc_enc = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                mock_kaggle_pkg=False,
                cli_args=["--verify-only"],
            )
            self.assertNotEqual(proc_enc.returncode, 0)
            self.assertIn("invalid csv", proc_enc.stdout.lower())

            # 2. --skip-existing succeeds with NO credentials when all 6 CSVs are valid
            fb.write_to_dir(raw_dir)
            proc_skip = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                mock_kaggle_pkg=False,
                cli_args=["--skip-existing"],
            )
            self.assertEqual(proc_skip.returncode, 0, proc_skip.stdout + proc_skip.stderr)
            self.assertIn("skipping download", proc_skip.stdout.lower())

            # 3. --skip-existing + --force does NOT skip; downloads into --raw-dir
            proc_force = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                kaggle_env={"KAGGLE_API_TOKEN": "tok_force_test"},
                mock_kaggle_pkg=True,
                mock_mode="all_6",
                cli_args=["--skip-existing", "--force", "--raw-dir", str(cli_raw_dir)],
            )
            self.assertEqual(proc_force.returncode, 0, proc_force.stdout + proc_force.stderr)
            for fname in REQUIRED_RAW_CSVS:
                self.assertTrue((cli_raw_dir / fname).is_file())

            # 4. fail_download mode -> exit 1 with manual fallback
            proc_fail = run_download_with_mock_kaggle(
                raw_dir=tmp_path / "fail_raw",
                home_dir=home_dir,
                kaggle_env={"KAGGLE_API_TOKEN": "tok_fail"},
                mock_kaggle_pkg=True,
                mock_mode="fail_download",
            )
            self.assertNotEqual(proc_fail.returncode, 0)
            self.assertIn("kaggle download failed", proc_fail.stderr.lower())
            self.assertIn("manual fallback", proc_fail.stderr.lower())

    def test_t5_10_kaggle_config_dir_access_token_txt_and_zip_cleanup(self) -> None:
        from scripts import download_olist  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="t5_kcfg_") as tmp:
            tmp_path = Path(tmp)
            cfg_dir = tmp_path / "custom_kaggle"
            cfg_dir.mkdir()
            token_file = cfg_dir / "access_token.txt"
            token_file.write_text("  tok_from_txt_123 \n", encoding="utf-8")

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("KAGGLE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_CONFIG_DIR")
            }
            clean_env["KAGGLE_CONFIG_DIR"] = str(cfg_dir)
            with mock.patch.dict(os.environ, clean_env, clear=True):
                src, tok = download_olist.discover_kaggle_credentials()
                self.assertEqual(src, f"file:{token_file}")
                self.assertEqual(tok, "tok_from_txt_123")

            # Verify leftover brazilian-ecommerce.zip is unlinked after unzip=True
            raw_dir = tmp_path / "raw_zip"
            raw_dir.mkdir()
            zip_path = raw_dir / download_olist.ZIP_FILENAME
            zip_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            fake_api = mock.MagicMock()
            fake_mod = SimpleNamespace(KaggleApi=lambda: fake_api)
            with (
                mock.patch.dict(os.environ, {"KAGGLE_API_TOKEN": "tok_x"}, clear=False),
                mock.patch.dict("sys.modules", {"kaggle.api.kaggle_api_extended": fake_mod}),
            ):
                download_olist.download_dataset(raw_dir=raw_dir, force=False, token_to_export=None)
            self.assertFalse(zip_path.exists(), "Leftover zip archive must be unlinked after download")


class TestTier5LoadBronzeAndPipelineOffline(unittest.TestCase):
    """Offline unit/mocked/subprocess adversarial tests for `load_bronze.py` and `run_pipeline.py`."""

    def test_t5_11_load_bronze_env_port_validation_and_raw_dir_whitespace(self) -> None:
        from scripts import load_bronze  # noqa: PLC0415

        with mock.patch.dict(os.environ, {"DATA_RAW_DIR": "  "}, clear=False):
            self.assertEqual(
                load_bronze.resolve_raw_dir("   "),
                (load_bronze.REPO_ROOT / "data" / "raw").resolve(),
            )

        with mock.patch.dict(
            os.environ,
            {
                "PGHOST": "  ",
                "PGPORT": "   ",
                "PGDATABASE": "  ",
                "POSTGRES_DB": "fallback_db",
                "PGUSER": " ",
                "POSTGRES_USER": "fallback_user",
                "PGPASSWORD": "   ",
                "POSTGRES_PASSWORD": "fallback_pw",
            },
            clear=True,
        ):
            params = load_bronze.get_connection_params()
            self.assertEqual(params["host"], "localhost")
            self.assertEqual(params["port"], 5432)
            self.assertEqual(params["dbname"], "fallback_db")
            self.assertEqual(params["user"], "fallback_user")
            self.assertEqual(params["password"], "fallback_pw")

        for bad_port in ("abc", "0", "-1", "65536"):
            with self.subTest(bad_port=bad_port), mock.patch.dict(
                os.environ, {"PGPORT": bad_port}, clear=True
            ):
                with self.assertRaises(ValueError):
                    load_bronze.get_connection_params()

    def test_t5_12_load_bronze_validate_raw_files_rejects_bad_headers_0byte_and_missing(self) -> None:
        from scripts import load_bronze  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="t5_lb_val_") as tmp:
            tmp_path = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                load_bronze.validate_raw_files(tmp_path / "does_not_exist")

            raw_dir = tmp_path / "raw"
            fb = build_happy_path_fixture()
            fb.write_to_dir(raw_dir)

            # Reordered columns
            (raw_dir / "olist_sellers_dataset.csv").write_text(
                "seller_zip_code_prefix,seller_id,seller_city,seller_state\n01001,s1,sp,SP\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_bronze.validate_raw_files(raw_dir)

            # Extra column
            (raw_dir / "olist_sellers_dataset.csv").write_text(
                "seller_id,seller_zip_code_prefix,seller_city,seller_state,extra\ns1,01001,sp,SP,x\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_bronze.validate_raw_files(raw_dir)

            # 0-byte CSV
            (raw_dir / "olist_sellers_dataset.csv").write_bytes(b"")
            with self.assertRaises(ValueError):
                load_bronze.validate_raw_files(raw_dir)

            # Missing CSV
            (raw_dir / "olist_sellers_dataset.csv").unlink()
            with self.assertRaises(FileNotFoundError):
                load_bronze.validate_raw_files(raw_dir)

            # Subprocess CLI fails with exit 1 on bad preflight
            proc = run_script("scripts/load_bronze.py", args=["--raw-dir", str(raw_dir)])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("pre-flight validation failed", proc.stderr.lower())

    def test_t5_13_load_bronze_mocked_copy_bom_chunk_newlines_rowcount_guard_and_partial_abort(self) -> None:
        from scripts import load_bronze  # noqa: PLC0415

        class _FakeCopy:
            def __init__(self, chunks: list[str]) -> None:
                self._chunks = chunks

            def __enter__(self) -> _FakeCopy:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                return None

            def write(self, data: str) -> None:
                self._chunks.append(data)

        class _FakeCursor:
            def __init__(self, conn: _FakeConn) -> None:
                self.conn = conn
                self.rowcount = -1

            def __enter__(self) -> _FakeCursor:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                return None

            def execute(self, query: Any, params: Any = None) -> None:
                self.conn.executed.append((str(query), params))

            def copy(self, stmt: Any) -> _FakeCopy:
                self.conn.executed.append((str(stmt), None))
                self.rowcount = self.conn.copy_rowcount
                return _FakeCopy(self.conn.copied_chunks)

            def fetchone(self) -> tuple[int]:
                return (self.conn.select_count,)

        class _FakeConn:
            def __init__(self, copy_rowcount: int, select_count: int) -> None:
                self.copy_rowcount = copy_rowcount
                self.select_count = select_count
                self.executed: list[tuple[str, Any]] = []
                self.copied_chunks: list[str] = []
                self.rolled_back = 0
                self.committed = 0

            @contextlib.contextmanager
            def transaction(self):
                try:
                    yield
                except Exception:
                    self.rolled_back += 1
                    raise
                else:
                    self.committed += 1

            def cursor(self) -> _FakeCursor:
                return _FakeCursor(self)

        with tempfile.TemporaryDirectory(prefix="t5_lb_mock_") as tmp:
            csv_path = Path(tmp) / "olist_sellers_dataset.csv"
            raw_text = (
                "seller_id,seller_zip_code_prefix,seller_city,seller_state\n"
                's1,01001,"sao ""paulo""\nnorte",SP\n'
                's2,20040,"niterói, centro",RJ\n'
            )
            raw_bytes = b"\xef\xbb\xbf" + raw_text.encode("utf-8")
            csv_path.write_bytes(raw_bytes)
            expected_sha = load_bronze.compute_sha256(csv_path)

            spec = load_bronze.BRONZE_TABLES[3]  # bronze.sellers
            conn_ok = _FakeConn(copy_rowcount=2, select_count=2)
            res = load_bronze.load_single_table(conn_ok, spec, csv_path, chunk_size=11)
            self.assertEqual(res["row_count"], 2)
            self.assertEqual(res["file_sha256"], expected_sha)
            self.assertEqual(conn_ok.committed, 1)
            self.assertEqual(conn_ok.rolled_back, 0)
            streamed = "".join(conn_ok.copied_chunks)
            self.assertFalse(streamed.startswith("\ufeff"))
            self.assertEqual(streamed, raw_text)

            # cur.rowcount mismatch guard triggers rollback and raises RuntimeError
            conn_bad = _FakeConn(copy_rowcount=1, select_count=2)
            with self.assertRaises(RuntimeError):
                load_bronze.load_single_table(conn_bad, spec, csv_path, chunk_size=11)
            self.assertEqual(conn_bad.rolled_back, 1)
            self.assertEqual(conn_bad.committed, 0)

            # Partial-run abort in load_bronze_tables stops on table 2 without calling table 3
            raw_dir = Path(tmp) / "raw"
            build_happy_path_fixture().write_to_dir(raw_dir)
            loaded_tables: list[str] = []

            def _fake_load_single(conn: Any, sp: Any, cp: Path) -> dict[str, Any]:
                if sp.qualified_name == "bronze.order_items":
                    raise RuntimeError("simulated copy failure")
                loaded_tables.append(sp.qualified_name)
                return {
                    "table_name": sp.qualified_name,
                    "source_file": cp.name,
                    "row_count": 1,
                    "file_sha256": "a" * 64,
                }

            with (
                mock.patch.object(load_bronze, "load_single_table", side_effect=_fake_load_single),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(RuntimeError):
                    load_bronze.load_bronze_tables(conn_ok, raw_dir)
            self.assertEqual(loaded_tables, ["bronze.orders"])

    def test_t5_14_run_pipeline_offline_preflight_tx_states_stage_order_and_skip_dq(self) -> None:
        from psycopg import pq  # noqa: PLC0415
        from scripts import run_pipeline  # noqa: PLC0415

        # 1. validate_sql_files detects missing & 0-byte SQL files
        with tempfile.TemporaryDirectory(prefix="t5_rp_") as tmp:
            fake_sql = Path(tmp) / "missing.sql"
            bad_step = run_pipeline.SQLStep("missing", fake_sql)
            with mock.patch.object(run_pipeline, "INIT_AND_BRONZE_DDL_STEPS", (bad_step,)):
                with self.assertRaises(FileNotFoundError):
                    run_pipeline.validate_sql_files(include_dq=False)

                fake_sql.write_text("", encoding="utf-8")
                with self.assertRaises(ValueError):
                    run_pipeline.validate_sql_files(include_dq=False)

        # 2. _ensure_idle_and_set_autocommit cleans up INTRANS and INERROR before toggling
        for status, expect_commit, expect_rb in (
            (pq.TransactionStatus.INTRANS, 1, 0),
            (pq.TransactionStatus.INERROR, 0, 1),
            (pq.TransactionStatus.IDLE, 0, 0),
        ):
            fake_conn = mock.MagicMock()
            fake_conn.info.transaction_status = status
            fake_conn.autocommit = False
            run_pipeline._ensure_idle_and_set_autocommit(fake_conn, True)
            self.assertEqual(fake_conn.commit.call_count, expect_commit)
            self.assertEqual(fake_conn.rollback.call_count, expect_rb)
            self.assertTrue(fake_conn.autocommit)

        # 3. Mocked run_pipeline stage order & --skip-dq
        executed_stages: list[str] = []

        class _MockConn:
            def __init__(self) -> None:
                self.autocommit = True
                self.info = SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE)
                self.rollback_calls = 0

            def __enter__(self) -> _MockConn:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                return None

            def commit(self) -> None:
                self.info.transaction_status = pq.TransactionStatus.IDLE

            def rollback(self) -> None:
                self.rollback_calls += 1
                self.info.transaction_status = pq.TransactionStatus.IDLE

            def execute(self, sql_text: str) -> None:
                pass

        def _record_step(conn: Any, step: run_pipeline.SQLStep) -> float:
            executed_stages.append(step.label)
            return 0.01

        def _record_bronze(conn: Any, raw_dir: Path) -> list[dict[str, Any]]:
            executed_stages.append("bronze_load")
            return [{"table_name": "bronze.orders"}]

        with (
            mock.patch.object(run_pipeline.psycopg, "connect", return_value=_MockConn()),
            mock.patch.object(run_pipeline, "_execute_sql_file", side_effect=_record_step),
            mock.patch.object(run_pipeline, "load_bronze_tables", side_effect=_record_bronze),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run_pipeline.run_pipeline(Path("."), {"host": "h", "port": 5432, "dbname": "d", "user": "u"}, skip_dq=False)
            self.assertEqual(
                executed_stages,
                [
                    "init_schemas",
                    "bronze_ddl",
                    "bronze_load",
                    "silver_ddl",
                    "silver_load",
                    "gold_ddl",
                    "gold_load",
                    "gold_views",
                    "dq_checks",
                ],
            )
            executed_stages.clear()
            run_pipeline.run_pipeline(Path("."), {"host": "h", "port": 5432, "dbname": "d", "user": "u"}, skip_dq=True)
            self.assertNotIn("dq_checks", executed_stages)

        # 4. _execute_sql_file rolls back INERROR on failure & main exits 1
        err_conn = _MockConn()

        def _boom(sql_text: str) -> None:
            err_conn.info.transaction_status = pq.TransactionStatus.INERROR
            raise RuntimeError("boom sql")

        err_conn.execute = _boom  # type: ignore[method-assign]
        with self.assertRaises(RuntimeError):
            run_pipeline._execute_sql_file(err_conn, run_pipeline.DQ_STEP)
        self.assertEqual(err_conn.rollback_calls, 1)

        with tempfile.TemporaryDirectory(prefix="t5_rp_cli_") as tmp:
            raw_dir = Path(tmp) / "raw"
            build_happy_path_fixture().write_to_dir(raw_dir)
            with (
                mock.patch.object(run_pipeline, "run_pipeline", side_effect=RuntimeError("mid-pipeline error")),
                mock.patch.dict(os.environ, {"DATA_RAW_DIR": str(raw_dir)}, clear=False),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = run_pipeline.main(["--raw-dir", str(raw_dir), "--skip-dq"])
                self.assertEqual(rc, 1)


class TestTier5ExportGoldHandoffOffline(unittest.TestCase):
    """Offline unit & mocked-DB tests for `scripts/export_gold_handoff.py`."""

    def test_t5_15_resolve_exports_dir_and_build_dataframe_edge_types(self) -> None:
        from datetime import date, datetime, timezone
        from scripts import export_gold_handoff  # noqa: PLC0415

        with mock.patch.dict(os.environ, {"DATA_EXPORTS_DIR": "   "}, clear=False):
            self.assertEqual(
                export_gold_handoff.resolve_exports_dir("   "),
                (export_gold_handoff.REPO_ROOT / "data" / "exports").resolve(),
            )

        with self.assertRaises(RuntimeError):
            export_gold_handoff._build_dataframe([], None)

        # BIGINT > 2^53 mixed with None must NOT suffer float64 precision loss
        big_val = (1 << 53) + 1  # 9007199254740993
        desc = [
            SimpleNamespace(name="big_id", type_code=20),
            SimpleNamespace(name="all_null_num", type_code=1700),
            SimpleNamespace(name="all_null_int", type_code=23),
            SimpleNamespace(name="all_null_date", type_code=1082),
            SimpleNamespace(name="all_null_ts", type_code=1114),
            SimpleNamespace(name="all_null_tstz", type_code=1184),
            SimpleNamespace(name="all_null_bool", type_code=16),
            SimpleNamespace(name="all_null_text", type_code=25),
            SimpleNamespace(name="dec_fallback", type_code=None),
        ]
        rows = [
            (big_val, None, None, None, None, None, None, None, Decimal("12.34")),
            (None, None, None, None, None, None, None, None, None),
        ]
        df, cols, num_cols = export_gold_handoff._build_dataframe(rows, desc)
        self.assertEqual(cols, [d.name for d in desc])
        self.assertEqual(str(df["big_id"].dtype), "Int64")
        self.assertEqual(int(df["big_id"].iloc[0]), big_val)
        self.assertTrue(df["big_id"].isna().iloc[1])
        self.assertIn("dec_fallback", num_cols)
        self.assertEqual(str(df["dec_fallback"].dtype), "float64")

        # Verify Parquet & CSV round-trip with mixed non-null date/ts/tstz/bool/text too
        rows_nonnull = [
            (
                big_val,
                Decimal("1.50"),
                42,
                date(2018, 3, 10),
                datetime(2018, 3, 10, 12, 0, 0),
                datetime(2018, 3, 10, 12, 0, 0, tzinfo=timezone.utc),
                True,
                "ok",
                Decimal("9.99"),
            ),
            (None, None, None, None, None, None, None, None, None),
        ]
        df2, _, _ = export_gold_handoff._build_dataframe(rows_nonnull, desc)
        self.assertEqual(int(df2["big_id"].iloc[0]), big_val)

    def test_t5_16_export_single_dataset_empty_readback_failures_and_arrow_exception_in_main(self) -> None:
        import pandas as pd  # noqa: PLC0415
        import pyarrow as pa  # noqa: PLC0415
        from scripts import export_gold_handoff  # noqa: PLC0415

        spec = export_gold_handoff.ExportSpec("sample_ds", "SELECT 1;")

        class _FakeCur:
            def __init__(self, rows: list[Any], desc: Any) -> None:
                self._rows = rows
                self.description = desc

            def __enter__(self) -> _FakeCur:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                return None

            def execute(self, q: str) -> None:
                pass

            def fetchall(self) -> list[Any]:
                return self._rows

        class _FakeConn:
            def __init__(self, rows: list[Any], desc: Any) -> None:
                self._rows = rows
                self._desc = desc

            def cursor(self) -> _FakeCur:
                return _FakeCur(self._rows, self._desc)

        with tempfile.TemporaryDirectory(prefix="t5_exp_") as tmp:
            exp_dir = Path(tmp) / "exports"
            desc = [SimpleNamespace(name="a", type_code=23), SimpleNamespace(name="b", type_code=25)]

            # 1. Empty 0-row dataset raises RuntimeError
            with self.assertRaisesRegex(RuntimeError, "empty"):
                export_gold_handoff.export_single_dataset(_FakeConn([], desc), spec, exp_dir)

            # 2. Happy mocked dataset succeeds
            conn_ok = _FakeConn([(1, "x"), (2, "y")], desc)
            summary = export_gold_handoff.export_single_dataset(conn_ok, spec, exp_dir)
            self.assertEqual(summary["rows"], 2)

            # 3. Read-back row count mismatch (Parquet)
            with mock.patch.object(
                export_gold_handoff.pq,
                "read_table",
                return_value=pa.Table.from_pandas(pd.DataFrame({"a": [1], "b": ["x"]})),
            ):
                with self.assertRaisesRegex(RuntimeError, "Parquet row count mismatch"):
                    export_gold_handoff.export_single_dataset(conn_ok, spec, exp_dir)

            # 4. Read-back column mismatch (CSV)
            with mock.patch.object(
                export_gold_handoff.pd,
                "read_csv",
                return_value=pd.DataFrame({"a": [1, 2], "wrong_col": ["x", "y"]}),
            ):
                with self.assertRaisesRegex(RuntimeError, "CSV column mismatch"):
                    export_gold_handoff.export_single_dataset(conn_ok, spec, exp_dir)

            # 5. Read-back numeric dtype mismatch (Parquet)
            with mock.patch.object(
                export_gold_handoff.pq,
                "read_table",
                return_value=pa.Table.from_pandas(pd.DataFrame({"a": ["1", "2"], "b": ["x", "y"]})),
            ):
                with self.assertRaisesRegex(RuntimeError, "Parquet numeric dtype check failed"):
                    export_gold_handoff.export_single_dataset(conn_ok, spec, exp_dir)

            # 6. ArrowTypeError / ArrowException caught cleanly by main() -> exit 1
            with mock.patch.object(
                export_gold_handoff,
                "export_all_handoffs",
                side_effect=pa.lib.ArrowTypeError("simulated pyarrow type error"),
            ):
                stderr_buf = io.StringIO()
                with contextlib.redirect_stderr(stderr_buf):
                    rc = export_gold_handoff.main(["--exports-dir", str(exp_dir)])
                self.assertEqual(rc, 1)
                self.assertIn("ArrowTypeError", stderr_buf.getvalue())


class TestTier5HelpersHardening(unittest.TestCase):
    """Offline tests for `tests/helpers.py` whitespace PG* stripping and safety guard."""

    def test_t5_17_resolve_db_config_strips_whitespace_and_refuses_prod_db(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PGHOST": "   ", "PGPORT": "  5433  ", "PGUSER": "  ", "PGPASSWORD": "   "},
            clear=True,
        ):
            cfg = resolve_db_config(TEST_DB_NAME)
            self.assertEqual(cfg["port"], 5433)
            self.assertTrue(cfg["host"])
            self.assertTrue(cfg["user"])
            self.assertTrue(cfg["password"])

        with self.assertRaises(ValueError):
            resolve_db_config("olist_dw")


class TestTier5LiveDBAdversarialSQLAndDQ(LiveDBTestCase):
    """Live PostgreSQL 16 adversarial SQL & DQ fault-injection tests (isolated `olist_dw_test`)."""

    def _run_happy(self, fb: OlistFixtureBuilder | None = None) -> Path:
        create_or_reset_test_database(self.db_cfg)
        raw_dir = self.raw_dir / "case_raw"
        if raw_dir.exists():
            for p in raw_dir.iterdir():
                p.unlink()
        (fb or build_happy_path_fixture()).write_to_dir(raw_dir)
        p = run_pipeline(self.db_cfg, raw_dir, self.exports_dir)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return raw_dir

    def test_t5_18_silver_rejects_null_purchase_ts_and_overlong_zip_prefix(self) -> None:
        import psycopg  # noqa: PLC0415

        # 1. Empty order_purchase_timestamp rejected cleanly by Silver DDL NOT NULL
        fb_null_purch = build_happy_path_fixture()
        fb_null_purch.add_order(
            "ord_null_purch",
            "cust_hp_1",
            "delivered",
            "",
            "2018-01-10 11:00:00",
            "2018-01-11 10:00:00",
            "2018-01-15 10:00:00",
            "2018-01-20 00:00:00",
        )
        create_or_reset_test_database(self.db_cfg)
        raw_1 = self.raw_dir / "null_purch"
        fb_null_purch.write_to_dir(raw_1)
        with connect_test_db(self.db_cfg, autocommit=True) as conn:
            execute_sql_file(conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
            execute_sql_file(conn, SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")
            self.assertEqual(run_load_bronze(self.db_cfg, raw_1).returncode, 0)
            execute_sql_file(conn, SQL_DIR / "02_silver" / "01_ddl_silver.sql")
            with self.assertRaises(psycopg.errors.NotNullViolation):
                execute_sql_file(conn, SQL_DIR / "02_silver" / "02_load_silver.sql")

        # 2. >5-char zip prefix fails loudly instead of silently truncating to 5 chars
        for entity in ("customer", "seller"):
            with self.subTest(entity=entity):
                fb_zip = build_happy_path_fixture()
                if entity == "customer":
                    fb_zip.add_customer("cust_badzip", "uniq_badzip", "123456", "sao paulo", "SP")
                else:
                    fb_zip.add_seller("sel_badzip", "123456", "sao paulo", "SP")
                create_or_reset_test_database(self.db_cfg)
                raw_2 = self.raw_dir / f"badzip_{entity}"
                fb_zip.write_to_dir(raw_2)
                with connect_test_db(self.db_cfg, autocommit=True) as conn:
                    execute_sql_file(conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
                    execute_sql_file(conn, SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")
                    self.assertEqual(run_load_bronze(self.db_cfg, raw_2).returncode, 0)
                    execute_sql_file(conn, SQL_DIR / "02_silver" / "01_ddl_silver.sql")
                    with self.assertRaises(psycopg.Error):
                        execute_sql_file(conn, SQL_DIR / "02_silver" / "02_load_silver.sql")

        # 3. 1-char, 4-char, and empty zip prefixes normalize properly ('00001', '01234', NULL)
        fb_good_zips = build_happy_path_fixture()
        fb_good_zips.add_customer("cust_z1", "uniq_z1", "1", "sao paulo", "SP")
        fb_good_zips.add_customer("cust_z4", "uniq_z4", "1234", "sao paulo", "SP")
        fb_good_zips.add_customer("cust_z0", "uniq_z0", "   ", "sao paulo", "SP")
        self._run_happy(fb_good_zips)
        with connect_test_db(self.db_cfg) as conn:
            rows = query_all(
                conn,
                "SELECT customer_id, customer_zip_code_prefix FROM silver.customers "
                "WHERE customer_id IN ('cust_z1', 'cust_z4', 'cust_z0');",
            )
            by_id = {r["customer_id"]: r["customer_zip_code_prefix"] for r in rows}
            self.assertEqual(by_id["cust_z1"], "00001")
            self.assertEqual(by_id["cust_z4"], "01234")
            self.assertIsNone(by_id["cust_z0"])

    def test_t5_19_silver_and_gold_edge_branches_dedup_carrier_dim_date_location_and_views(self) -> None:
        import psycopg  # noqa: PLC0415

        fb = build_happy_path_fixture()
        # Duplicate PT category with blank vs non-blank EN + mixed-case padded PT in products
        fb.add_category_translation("dup_cat", "")
        fb.add_category_translation("  DUP_CAT ", "duplicate_resolved")
        fb.add_product("prod_dup_cat", "  DuP_CaT ", "10", "20", "1", "100", "10", "10", "10")
        fb.add_product("prod_tie_a", "cama_mesa_banho", "10", "20", "1", "100", "10", "10", "10")
        fb.add_product("prod_tie_b", "beleza_saude", "10", "20", "1", "100", "10", "10", "10")

        # Customer with NULL zip/city for dim_location '00000'/'unknown' fallback
        fb.add_customer("cust_null_loc", "uniq_null_loc", "", "", "SP")
        # Order with carrier < purchase (branch 2) -> has_carrier_date_anomaly=TRUE, still evaluable
        fb.add_order(
            "ord_carrier_lt_purch",
            "cust_null_loc",
            "delivered",
            "2018-03-03 10:00:00",  # Saturday (ISODOW=6)
            "2018-03-04 10:00:00",  # Sunday (ISODOW=7)
            "2018-03-03 08:00:00",  # carrier < purchase
            "2018-03-07 10:00:00",
            "2018-03-10 00:00:00",
        )
        fb.add_order_item("ord_carrier_lt_purch", 1, "prod_dup_cat", "sel_hp_1", "2018-03-05 10:00:00", "50.00", "5.00")

        # Non-delivered order with carrier IS NULL -> has_carrier_date_anomaly=FALSE
        fb.add_order(
            "ord_shipped_no_carrier",
            "cust_hp_1",
            "shipped",
            "2018-03-05 10:00:00",  # Monday (ISODOW=1)
            "2018-03-05 11:00:00",
            "",
            "",
            "2018-03-15 00:00:00",
        )
        fb.add_order_item("ord_shipped_no_carrier", 1, "prod_tie_b", "sel_hp_1", "2018-03-06 11:00:00", "20.00", "5.00")

        # Primary category tie-break: bed_bath_table (50) vs health_beauty (50) -> bed_bath_table ASC wins
        fb.add_order(
            "ord_cat_tie",
            "cust_hp_1",
            "delivered",
            "2018-03-06 10:00:00",
            "2018-03-06 11:00:00",
            "2018-03-07 10:00:00",
            "2018-03-09 10:00:00",
            "2018-03-12 00:00:00",
        )
        fb.add_order_item("ord_cat_tie", 1, "prod_tie_b", "sel_hp_1", "2018-03-07 11:00:00", "50.00", "5.00")
        fb.add_order_item("ord_cat_tie", 2, "prod_tie_a", "sel_hp_1", "2018-03-07 11:00:00", "50.00", "5.00")

        # Unapproved order -> UNAPPROVED bucket must sort LAST in vw_monthly_delay_audit with NULL delay_rate
        fb.add_order("ord_unapp_last", "cust_hp_1", "canceled", "2017-01-01 10:00:00", "", "", "", "2017-01-10 00:00:00")

        self._run_happy(fb)
        with connect_test_db(self.db_cfg) as conn:
            self.assertEqual(
                query_scalar(conn, "SELECT category_name_en FROM silver.products WHERE product_id = 'prod_dup_cat';"),
                "duplicate_resolved",
            )
            a_car = query_one(
                conn,
                "SELECT has_carrier_date_anomaly, is_evaluable FROM silver.order_audit "
                "WHERE order_id = 'ord_carrier_lt_purch';",
            )
            self.assertTrue(a_car["has_carrier_date_anomaly"])
            self.assertTrue(a_car["is_evaluable"])
            self.assertFalse(
                query_scalar(
                    conn,
                    "SELECT has_carrier_date_anomaly FROM silver.order_audit WHERE order_id = 'ord_shipped_no_carrier';",
                )
            )

            # dim_date ISODOW & is_weekend checks (2018-03-03 Sat=6, 2018-03-04 Sun=7, 2018-03-05 Mon=1)
            dates = {
                str(r["full_date"]): r
                for r in query_all(
                    conn,
                    "SELECT full_date, day_of_week, is_weekend FROM gold.dim_date "
                    "WHERE full_date IN ('2018-03-03', '2018-03-04', '2018-03-05');",
                )
            }
            self.assertEqual(dates["2018-03-03"]["day_of_week"], 6)
            self.assertTrue(dates["2018-03-03"]["is_weekend"])
            self.assertEqual(dates["2018-03-04"]["day_of_week"], 7)
            self.assertTrue(dates["2018-03-04"]["is_weekend"])
            self.assertEqual(dates["2018-03-05"]["day_of_week"], 1)
            self.assertFalse(dates["2018-03-05"]["is_weekend"])

            # dim_location fallback for NULL zip/city
            loc_fb = query_one(
                conn,
                "SELECT zip_code_prefix, city, state, region FROM gold.dim_location "
                "WHERE zip_code_prefix = '00000' AND city = 'unknown' AND state = 'SP';",
            )
            self.assertEqual(loc_fb["region"], "SE")

            # primary_category_en alphabetical tie-break
            self.assertEqual(
                query_scalar(
                    conn,
                    "SELECT primary_category_en FROM gold.fact_order_delivery WHERE order_id = 'ord_cat_tie';",
                ),
                "bed_bath_table",
            )

            # vw_monthly_delay_audit UNAPPROVED sorts LAST and has NULL rates when denom=0
            audit_rows = query_all(conn, "SELECT * FROM gold.vw_monthly_delay_audit;")
            self.assertEqual(audit_rows[-1]["approval_year_month"], "UNAPPROVED")
            self.assertIsNone(audit_rows[-1]["approved_exclusion_rate"])
            self.assertIsNone(audit_rows[-1]["delay_rate"])

            # All 7 metrics in vw_layer_reconciliation
            rec_names = {r["metric_name"] for r in query_all(conn, "SELECT metric_name FROM gold.vw_layer_reconciliation;")}
            self.assertEqual(
                rec_names,
                {
                    "order_count",
                    "order_item_count",
                    "total_item_price",
                    "total_freight_value",
                    "delivery_item_count",
                    "delivery_total_price",
                    "delivery_total_freight",
                },
            )

            # Non-IBGE 2-letter UF ('XX') rejected cleanly during Gold load (region IS NULL -> NotNullViolation)
            conn.execute("INSERT INTO silver.customers VALUES ('cust_xx', 'uniq_xx', '01001', 'cidade', 'XX');")
            conn.commit()
            with self.assertRaises(psycopg.errors.NotNullViolation):
                execute_sql_file(conn, SQL_DIR / "03_gold" / "02_load_gold.sql")

            # Empty silver.orders -> 0 rows in gold.dim_date without error
            conn.rollback()
            conn.execute(
                "TRUNCATE TABLE silver.order_audit, silver.order_items, silver.orders, "
                "silver.products, silver.sellers, silver.customers CASCADE;"
            )
            conn.commit()
            execute_sql_file(conn, SQL_DIR / "03_gold" / "02_load_gold.sql")
            self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM gold.dim_date;"), 0)

    def test_t5_20_dq_checks_catches_all_new_and_untested_fault_injections(self) -> None:
        import psycopg  # noqa: PLC0415

        faults = (
            "unreferenced_silver_customer_deleted",
            "bronze_products_count_mismatch",
            "bronze_sellers_count_mismatch",
            "corrupt_total_order_value",
            "corrupt_freight_ratio_nonzero_price",
            "corrupt_freight_ratio_zero_price",
            "corrupt_delay_days_only",
            "corrupt_fact_item_total_value",
            "audit_fact_exclusion_mismatch",
            "ingestion_log_non_hex_sha",
            "ingestion_log_rowcount_mismatch",
            "monthly_audit_hierarchy_corrupt",
        )
        for fault in faults:
            with self.subTest(fault=fault):
                fb = build_happy_path_fixture()
                fb.add_customer("cust_unref", "uniq_unref", "01001", "sao paulo", "SP")
                fb.add_order(
                    "ord_zp",
                    "cust_hp_1",
                    "delivered",
                    "2018-02-11 10:00:00",
                    "2018-02-11 11:00:00",
                    "2018-02-12 10:00:00",
                    "2018-02-14 10:00:00",
                    "2018-02-16 00:00:00",
                )
                fb.add_order_item("ord_zp", 1, "prod_hp_1", "sel_hp_1", "2018-02-13 10:00:00", "0.00", "10.00")
                self._run_happy(fb)

                with connect_test_db(self.db_cfg) as conn:
                    if fault == "unreferenced_silver_customer_deleted":
                        conn.execute("DELETE FROM silver.customers WHERE customer_id = 'cust_unref';")
                    elif fault == "bronze_products_count_mismatch":
                        conn.execute(
                            "INSERT INTO bronze.products (product_id) VALUES ('extra_bronze_prod');"
                        )
                    elif fault == "bronze_sellers_count_mismatch":
                        conn.execute(
                            "INSERT INTO bronze.sellers (seller_id) VALUES ('extra_bronze_sel');"
                        )
                    elif fault == "corrupt_total_order_value":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET total_order_value = total_order_value + 1.00 "
                            "WHERE order_id = 'ord_hp_1';"
                        )
                    elif fault == "corrupt_freight_ratio_nonzero_price":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET freight_ratio = 0.999999 "
                            "WHERE order_id = 'ord_hp_1';"
                        )
                    elif fault == "corrupt_freight_ratio_zero_price":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET freight_ratio = 0.500000 "
                            "WHERE order_id = 'ord_zp';"
                        )
                    elif fault == "corrupt_delay_days_only":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET delay_days = delay_days + 5 "
                            "WHERE order_id = 'ord_hp_2';"
                        )
                    elif fault == "corrupt_fact_item_total_value":
                        conn.execute(
                            "UPDATE gold.fact_order_items SET item_total_value = item_total_value + 2.00 "
                            "WHERE order_id = 'ord_hp_1' AND order_item_id = 1;"
                        )
                    elif fault == "audit_fact_exclusion_mismatch":
                        conn.execute(
                            "UPDATE silver.order_audit SET has_carrier_date_anomaly = TRUE "
                            "WHERE order_id = 'ord_hp_1';"
                        )
                    elif fault == "ingestion_log_non_hex_sha":
                        conn.execute(
                            "UPDATE bronze.ingestion_log SET file_sha256 = REPEAT('z', 64) "
                            "WHERE table_name = 'bronze.orders';"
                        )
                    elif fault == "ingestion_log_rowcount_mismatch":
                        conn.execute(
                            "UPDATE bronze.ingestion_log SET row_count = row_count + 1 "
                            "WHERE table_name = 'bronze.orders';"
                        )
                    elif fault == "monthly_audit_hierarchy_corrupt":
                        conn.execute(
                            "UPDATE gold.fact_order_delivery SET order_approved_at = NULL "
                            "WHERE order_id = 'ord_hp_1';"
                        )
                    conn.commit()
                    with self.assertRaises(psycopg.errors.RaiseException):
                        execute_sql_file(conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")


class TestTier5LiveDBScriptsAdversarial(LiveDBTestCase):
    """Live PostgreSQL 16 adversarial CLI/script integration tests (isolated `olist_dw_test`)."""

    def test_t5_21_live_load_bronze_quoted_newlines_and_partial_abort(self) -> None:
        create_or_reset_test_database(self.db_cfg)
        with connect_test_db(self.db_cfg, autocommit=True) as conn:
            execute_sql_file(conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
            execute_sql_file(conn, SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")

        raw_dir = self.raw_dir / "nl_raw"
        fb = build_happy_path_fixture()
        fb.add_seller("sel_nl", "01001", 'cidade "sul"\nbloco 2, apto 3', "SP")
        fb.write_to_dir(raw_dir)
        proc = run_load_bronze(self.db_cfg, raw_dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        with connect_test_db(self.db_cfg) as conn:
            city = query_scalar(
                conn, "SELECT seller_city FROM bronze.sellers WHERE seller_id = 'sel_nl';"
            )
            self.assertEqual(city, 'cidade "sul"\nbloco 2, apto 3')

        # Corrupt olist_customers_dataset.csv data row count mismatch (extra column in body) -> partial abort
        raw_bad = self.raw_dir / "bad_body"
        fb.write_to_dir(raw_bad)
        with (raw_bad / "olist_customers_dataset.csv").open("a", encoding="utf-8") as fh:
            fh.write("bad,row,with,too,many,columns\n")
        create_or_reset_test_database(self.db_cfg)
        with connect_test_db(self.db_cfg, autocommit=True) as conn:
            execute_sql_file(conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
            execute_sql_file(conn, SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")
        proc_bad = run_load_bronze(self.db_cfg, raw_bad)
        self.assertNotEqual(proc_bad.returncode, 0)
        with connect_test_db(self.db_cfg) as conn:
            # Earlier table (orders) committed, failed table (customers) rolled back with no false log
            self.assertGreater(query_scalar(conn, "SELECT COUNT(*) FROM bronze.orders;"), 0)
            self.assertEqual(query_scalar(conn, "SELECT COUNT(*) FROM bronze.customers;"), 0)
            self.assertEqual(
                query_scalar(
                    conn,
                    "SELECT COUNT(*) FROM bronze.ingestion_log WHERE table_name = 'bronze.customers';",
                ),
                0,
            )

    def test_t5_22_live_run_pipeline_skip_dq_and_export_cli_flags(self) -> None:
        create_or_reset_test_database(self.db_cfg)
        raw_dir = self.raw_dir / "cli_raw"
        exp_dir = self.exports_dir / "cli_exports"
        build_happy_path_fixture().write_to_dir(raw_dir)

        env = build_isolated_env(db_cfg=self.db_cfg)
        p = run_script(
            "scripts/run_pipeline.py",
            args=["--raw-dir", str(raw_dir), "--skip-dq"],
            env=env,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("--skip-dq", p.stdout)

        e = run_script(
            "scripts/export_gold_handoff.py",
            args=["--exports-dir", str(exp_dir)],
            env=env,
        )
        self.assertEqual(e.returncode, 0, e.stdout + e.stderr)
        self.assertTrue((exp_dir / "vw_orders_modeling_base.parquet").is_file())

        # Empty modeling view causes export_gold_handoff.py to fail with exit 1
        with connect_test_db(self.db_cfg, autocommit=True) as conn:
            conn.execute("UPDATE gold.fact_order_delivery SET is_evaluable = FALSE;")
        e_empty = run_script(
            "scripts/export_gold_handoff.py",
            args=["--exports-dir", str(exp_dir)],
            env=env,
        )
        self.assertNotEqual(e_empty.returncode, 0)
        self.assertIn("empty", e_empty.stderr.lower())
