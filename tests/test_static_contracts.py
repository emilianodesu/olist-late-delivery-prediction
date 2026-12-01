"""Always-on static, structural, CLI-mock, and SQL contract tests.

These tests use Python standard library (plus `docker compose config` when the
`docker` binary is available) and NEVER require Docker daemon or PostgreSQL to run.
"""

from __future__ import annotations

import json
import py_compile
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    DOCS_DIR,
    EXCLUSION_REASONS_HIERARCHY,
    EXPORT_BASENAMES,
    IBGE_UF_TO_REGION,
    LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS,
    REPO_ROOT,
    REQUIRED_RAW_CSVS,
    SCRIPTS_DIR,
    SQL_DIR,
    parse_env_file,
    run_download_with_mock_kaggle,
)


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise AssertionError(f"Required project file missing: {path}")
    return path.read_text(encoding="utf-8")


def _strip_sql_comments(sql_text: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql_text, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", no_block)


def _find_top_level_keyword(sql_text: str, keyword: str, start: int = 0) -> re.Match[str] | None:
    """Find first occurrence of `keyword` at parenthesis depth 0 outside single-quoted strings."""
    kw_re = re.compile(rf"\b{re.escape(keyword)}\b", flags=re.IGNORECASE)
    depth = 0
    in_quote = False
    i = start
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and sql_text[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
            i += 1
            continue
        if ch == "'":
            in_quote = True
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            prev_is_word = i > 0 and (sql_text[i - 1].isalnum() or sql_text[i - 1] == "_")
            if not prev_is_word:
                m = kw_re.match(sql_text, i)
                if m:
                    return m
        i += 1
    return None


def _extract_view_select_projection(views_sql: str, view_fqname: str) -> tuple[str, str]:
    """Extract `(view_block, main_select_projection)` for `CREATE [OR REPLACE] VIEW <view_fqname>`."""
    view_match = re.search(
        rf"\bcreate\s+(?:or\s+replace\s+)?view\s+{re.escape(view_fqname)}\b(.*?);",
        views_sql,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if not view_match:
        raise AssertionError(f"Could not locate CREATE VIEW definition for {view_fqname}")
    view_tail = view_match.group(1)
    as_match = _find_top_level_keyword(view_tail, "as", 0)
    if not as_match:
        raise AssertionError(f"Could not locate AS keyword in view definition for {view_fqname}")
    view_body = view_tail[as_match.end() :]
    sel_match = _find_top_level_keyword(view_body, "select", 0)
    if not sel_match:
        raise AssertionError(f"Could not locate top-level SELECT in view definition for {view_fqname}")
    from_match = _find_top_level_keyword(view_body, "from", sel_match.end())
    if not from_match:
        raise AssertionError(f"Could not locate top-level FROM in view definition for {view_fqname}")
    projection = view_body[sel_match.end() : from_match.start()]
    return view_body, projection


def _split_top_level_select_items(projection: str) -> list[str]:
    """Split a SELECT projection at top-level commas (parenthesis depth 0 outside `'...'` strings)."""
    items: list[str] = []
    depth = 0
    in_quote = False
    start = 0
    i = 0
    n = len(projection)
    while i < n:
        ch = projection[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and projection[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
            i += 1
            continue
        if ch == "'":
            in_quote = True
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            items.append(projection[start:i].strip())
            start = i + 1
        i += 1
    tail = projection[start:].strip()
    if tail:
        items.append(tail)
    return items


def _find_direct_int_casts_without_numeric(
    sql_text: str, cols: tuple[str, ...]
) -> list[tuple[str, str]]:
    """Return `(col, expr)` for any integer cast on `cols` lacking an intermediate `NUMERIC`/`DECIMAL` cast."""
    violations: list[tuple[str, str]] = []
    cast_re = re.compile(r"(?:::\s*|\bas\s+)int(?:eger|4)?\b", flags=re.IGNORECASE)
    stop_kw_re = re.compile(
        r"\b(?:select|then|else|when|from|where|join|on|set|values|and|or)\b",
        flags=re.IGNORECASE,
    )
    for m in cast_re.finditer(sql_text):
        idx = m.start() - 1
        depth = 0
        start = 0
        while idx >= 0:
            ch = sql_text[idx]
            if ch == ")":
                depth += 1
            elif ch == "(":
                if depth > 0:
                    depth -= 1
                else:
                    start = idx + 1
                    break
            elif depth == 0 and ch in (",", ";", "="):
                start = idx + 1
                break
            idx -= 1
        expr = sql_text[start : m.start()]
        # Trim at last top-level SQL clause keyword if present outside nested parens
        last_kw_end = 0
        scan_depth = 0
        i = 0
        while i < len(expr):
            c = expr[i]
            if c == "(":
                scan_depth += 1
            elif c == ")":
                scan_depth = max(0, scan_depth - 1)
            elif scan_depth == 0:
                prev_word = i > 0 and (expr[i - 1].isalnum() or expr[i - 1] == "_")
                if not prev_word:
                    km = stop_kw_re.match(expr, i)
                    if km:
                        last_kw_end = km.end()
                        i = km.end()
                        continue
            i += 1
        expr = expr[last_kw_end:].strip()
        for col in cols:
            if re.search(rf"\b{re.escape(col)}\b", expr, flags=re.IGNORECASE):
                if not re.search(r"\b(?:numeric|decimal)\b", expr, flags=re.IGNORECASE):
                    violations.append((col, expr))
    return violations


class TestStaticRepoAndInfraContracts(unittest.TestCase):
    """Static verification of repository layout, Git, Docker Compose, and Python syntax."""

    def test_required_repo_layout_exists(self) -> None:
        expected_files = [
            REPO_ROOT / "README.md",
            REPO_ROOT / ".gitignore",
            REPO_ROOT / ".env.example",
            REPO_ROOT / "docker-compose.yml",
            REPO_ROOT / "requirements.txt",
            REPO_ROOT / "data" / "raw" / ".gitkeep",
            REPO_ROOT / "data" / "exports" / ".gitkeep",
            SQL_DIR / "00_init" / "01_create_schemas.sql",
            SQL_DIR / "01_bronze" / "01_ddl_bronze.sql",
            SQL_DIR / "02_silver" / "01_ddl_silver.sql",
            SQL_DIR / "02_silver" / "02_load_silver.sql",
            SQL_DIR / "03_gold" / "01_ddl_gold.sql",
            SQL_DIR / "03_gold" / "02_load_gold.sql",
            SQL_DIR / "03_gold" / "03_views_handoff.sql",
            SQL_DIR / "04_quality" / "01_dq_checks.sql",
            SCRIPTS_DIR / "download_olist.py",
            SCRIPTS_DIR / "load_bronze.py",
            SCRIPTS_DIR / "run_pipeline.py",
            SCRIPTS_DIR / "export_gold_handoff.py",
            DOCS_DIR / "data_dictionary.md",
        ]
        missing = [str(p.relative_to(REPO_ROOT)) for p in expected_files if not p.is_file()]
        self.assertEqual(missing, [], f"Missing required files: {missing}")

    def test_env_example_has_all_required_keys_and_defaults(self) -> None:
        env_example = REPO_ROOT / ".env.example"
        parsed = parse_env_file(env_example)
        expected = {
            "POSTGRES_DB": "olist_dw",
            "POSTGRES_USER": "olist",
            "POSTGRES_PASSWORD": "olist_password",
            "PGHOST": "localhost",
            "PGPORT": "5432",
            "PGDATABASE": "olist_dw",
            "PGUSER": "olist",
            "PGPASSWORD": "olist_password",
        }
        for key, default_val in expected.items():
            self.assertIn(key, parsed, f"Missing {key} in .env.example")
            self.assertEqual(parsed[key], default_val, f"Unexpected default for {key}")

    def test_gitignore_protects_secrets_venv_and_raw_data(self) -> None:
        content = _read_text(REPO_ROOT / ".gitignore")
        for token in (".env", ".venv", "data/raw/*.csv", "__pycache__"):
            self.assertIn(token, content, f".gitignore must ignore {token!r}")

    def test_git_initialized_without_commit_and_ignores_work_correctly(self) -> None:
        self.assertTrue((REPO_ROOT / ".git").exists(), ".git directory must exist (git init)")
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(status.returncode, 0, f"git status failed: {status.stderr}")

        inside = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(inside.returncode, 0, f"git rev-parse failed: {inside.stderr}")
        self.assertEqual(inside.stdout.strip(), "true", "Repository must be a valid Git worktree")

        # Sensitive/raw files must never be tracked by Git
        tracked = subprocess.run(
            ["git", "ls-files", ".env", ".venv", "data/raw/*.csv", "data/raw/*.zip"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(tracked.returncode, 0)
        self.assertEqual(
            tracked.stdout.strip(),
            "",
            f"Sensitive or raw files must not be tracked by Git: {tracked.stdout.strip()}",
        )

        # Verify git check-ignore on sensitive/raw paths vs .gitkeep
        for ignored_path in (".env", ".venv/bin/python", "data/raw/olist_orders_dataset.csv", "data/raw/archive.zip"):
            chk = subprocess.run(
                ["git", "check-ignore", "-q", ignored_path],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(chk.returncode, 0, f"Expected {ignored_path!r} to be gitignored")

        for tracked_placeholder in ("data/raw/.gitkeep", "data/exports/.gitkeep"):
            chk = subprocess.run(
                ["git", "check-ignore", "-q", tracked_placeholder],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(chk.returncode, 0, f"Placeholder {tracked_placeholder!r} must NOT be gitignored")

    def test_requirements_txt_contains_all_core_libraries(self) -> None:
        req_text = _read_text(REPO_ROOT / "requirements.txt").lower()
        for pkg in ("kaggle", "psycopg", "pandas", "pyarrow", "python-dotenv"):
            self.assertIn(pkg, req_text, f"requirements.txt missing {pkg}")

    def test_docker_compose_contract_and_interpolation(self) -> None:
        compose_path = REPO_ROOT / "docker-compose.yml"
        compose_text = _read_text(compose_path)
        self.assertIn("postgres:16-alpine", compose_text)
        self.assertIn("pg_isready", compose_text)
        self.assertIn("olist_pgdata", compose_text)
        self.assertIn("5432", compose_text)
        self.assertIn("${POSTGRES_DB", compose_text)

        docker_bin = shutil.which("docker")
        if docker_bin:
            proc = subprocess.run(
                [docker_bin, "compose", "-f", str(compose_path), "config", "--format", "json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"docker compose config failed: {proc.stderr}")
            cfg = json.loads(proc.stdout)
            services = cfg.get("services", {})
            self.assertIn("postgres", services)
            pg_svc = services["postgres"]
            self.assertEqual(pg_svc.get("image"), "postgres:16-alpine")
            self.assertIn("olist_pgdata", cfg.get("volumes", {}))
            self.assertIn("healthcheck", pg_svc)

            # Test PGPORT=5433 env interpolation
            import os

            env_5433 = os.environ.copy()
            env_5433["PGPORT"] = "5433"
            proc_5433 = subprocess.run(
                [docker_bin, "compose", "-f", str(compose_path), "config", "--format", "json"],
                cwd=str(REPO_ROOT),
                env=env_5433,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_5433.returncode, 0)
            cfg_5433 = json.loads(proc_5433.stdout)
            ports = cfg_5433["services"]["postgres"].get("ports", [])
            self.assertTrue(
                any(str(p.get("published")) == "5433" and int(p.get("target", 0)) == 5432 for p in ports),
                f"Expected published=5433 -> target=5432 in compose ports, got {ports}",
            )

    def test_python_scripts_and_tests_compile_cleanly(self) -> None:
        py_files = sorted((SCRIPTS_DIR).glob("*.py")) + sorted((REPO_ROOT / "tests").glob("*.py"))
        self.assertGreaterEqual(len(py_files), 12)
        for py_file in py_files:
            with self.subTest(file=py_file.name):
                py_compile.compile(str(py_file), doraise=True)

    def test_python_scripts_use_non_overriding_dotenv(self) -> None:
        for script_name in ("download_olist.py", "load_bronze.py", "run_pipeline.py", "export_gold_handoff.py"):
            txt = _read_text(SCRIPTS_DIR / script_name)
            self.assertIn("load_dotenv", txt, f"{script_name} should load .env via python-dotenv")
            self.assertNotIn(
                "override=True",
                txt,
                f"{script_name} must NOT set load_dotenv(override=True) so process env vars take precedence",
            )


class TestStaticSQLContracts(unittest.TestCase):
    """Static structural and contract checks across `sql/**/*.sql`."""

    def test_00_init_creates_three_schemas_idempotently(self) -> None:
        sql_text = _strip_sql_comments(_read_text(SQL_DIR / "00_init" / "01_create_schemas.sql")).lower()
        for schema in ("bronze", "silver", "gold"):
            self.assertRegex(
                sql_text,
                rf"create\s+schema\s+if\s+not\s+exists\s+{schema}\b",
                f"Expected idempotent CREATE SCHEMA IF NOT EXISTS {schema}",
            )
        self.assertNotIn("drop schema", sql_text)

    def test_01_bronze_ddl_preserves_kaggle_typos_and_ingestion_log(self) -> None:
        sql_text = _strip_sql_comments(_read_text(SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")).lower()
        for tbl in (
            "bronze.orders",
            "bronze.order_items",
            "bronze.products",
            "bronze.sellers",
            "bronze.customers",
            "bronze.category_translation",
            "bronze.ingestion_log",
        ):
            self.assertIn(tbl, sql_text)
        self.assertIn("product_name_lenght", sql_text)
        self.assertIn("product_description_lenght", sql_text)
        for raw_col in (
            "product_name_lenght",
            "product_description_lenght",
            "order_id",
            "price",
            "customer_zip_code_prefix",
            "seller_zip_code_prefix",
        ):
            self.assertRegex(
                sql_text,
                rf"\b{raw_col}\s+text\b",
                f"Expected Bronze raw column {raw_col!r} to be declared TEXT",
            )
            self.assertNotRegex(
                sql_text,
                rf"\b{raw_col}\s+(?:int|integer|bigint|smallint|numeric|decimal|real|double|float|timestamp|timestamptz|date|varchar|char|character|boolean|bool)\b",
                f"Bronze raw column {raw_col!r} must be TEXT, not typed",
            )
        for col in ("log_id", "table_name", "source_file", "loaded_at", "row_count", "file_sha256"):
            self.assertIn(col, sql_text)

    def test_02_silver_ddl_fixes_typos_and_enforces_audit_contract(self) -> None:
        sql_text = _strip_sql_comments(_read_text(SQL_DIR / "02_silver" / "01_ddl_silver.sql")).lower()
        for tbl in (
            "silver.customers",
            "silver.sellers",
            "silver.products",
            "silver.orders",
            "silver.order_items",
            "silver.order_audit",
        ):
            self.assertIn(tbl, sql_text)
        self.assertIn("product_name_length", sql_text)
        self.assertIn("product_description_length", sql_text)
        self.assertIn("category_name_en", sql_text)
        self.assertIn("has_carrier_date_anomaly", sql_text)
        self.assertIn("is_evaluable", sql_text)
        self.assertIn("primary key", sql_text)
        self.assertIn("references", sql_text)
        for reason in EXCLUSION_REASONS_HIERARCHY:
            self.assertIn(f"'{reason}'", sql_text, f"Missing exclusion_reason {reason!r} in silver DDL")
        # order_estimated_delivery_date must be nullable so missing_estimated_date can be audited
        self.assertNotRegex(
            sql_text,
            r"order_estimated_delivery_date\s+timestamp(?:\s+without\s+time\s+zone)?\s+not\s+null",
            "silver.orders.order_estimated_delivery_date must allow NULL for missing_estimated_date audit",
        )

    def test_02_silver_load_handles_float_ints_normalization_and_unknown_category(self) -> None:
        sql_text = _strip_sql_comments(_read_text(SQL_DIR / "02_silver" / "02_load_silver.sql")).lower()
        self.assertIn("lpad", sql_text)
        self.assertIn("upper", sql_text)
        self.assertIn("lower", sql_text)
        self.assertIn("left join", sql_text)
        self.assertIn("'unknown'", sql_text)
        self.assertRegex(
            sql_text,
            r"(?:::\s*(?:numeric|decimal)\b(?:\s*\([^)]*\))?\s*\)*\s*::\s*int(?:eger|4)?\b|"
            r"trunc\s*\([^;]*(?:::\s*(?:numeric|decimal)\b|\bas\s+(?:numeric|decimal)\b)|"
            r"(?:round|floor|ceil(?:ing)?)\s*\([^;]*(?:::\s*(?:numeric|decimal)\b|\bas\s+(?:numeric|decimal)\b)[^;]*\)\s*(?:::\s*int(?:eger|4)?\b|\bas\s+int(?:eger|4)?\b)|"
            r"cast\s*\([^;]*(?:::\s*(?:numeric|decimal)\b|\bas\s+(?:numeric|decimal)\b)[^;]*\)\s*::\s*int(?:eger|4)?\b|"
            r"cast\s*\([^;]*(?:::\s*(?:numeric|decimal)\b|\bas\s+(?:numeric|decimal)\b)[^;]*\bas\s+int(?:eger|4)?\b\s*\))",
            "Expected explicit ::NUMERIC::INTEGER (or ROUND/TRUNC/FLOOR/CEIL/CAST with NUMERIC/DECIMAL) cast for Kaggle float-int strings",
        )
        direct_int_violations = _find_direct_int_casts_without_numeric(
            sql_text,
            ("product_name_lenght", "product_description_lenght", "product_photos_qty", "order_item_id"),
        )
        self.assertEqual(
            direct_int_violations,
            [],
            f"Direct ::INTEGER/::INT cast without intermediate ::NUMERIC found: {direct_int_violations}",
        )
        for reason in EXCLUSION_REASONS_HIERARCHY:
            self.assertIn(f"'{reason}'", sql_text)

    def test_03_gold_ddl_and_load_cover_27_ufs_and_multiseller_rules(self) -> None:
        ddl = _strip_sql_comments(_read_text(SQL_DIR / "03_gold" / "01_ddl_gold.sql")).lower()
        load = _strip_sql_comments(_read_text(SQL_DIR / "03_gold" / "02_load_gold.sql")).lower()
        combined = ddl + "\n" + load
        for rel in (
            "gold.dim_date",
            "gold.dim_product",
            "gold.dim_seller",
            "gold.dim_location",
            "gold.fact_order_items",
            "gold.fact_order_delivery",
        ):
            self.assertIn(rel, combined)
        for uf in IBGE_UF_TO_REGION:
            self.assertIn(f"'{uf.lower()}'", combined, f"Missing IBGE UF {uf} in gold DDL/load SQL")
        for region in ("'n'", "'ne'", "'co'", "'se'", "'s'"):
            self.assertIn(region, combined)
        for col in (
            "primary_seller_id",
            "is_multi_seller",
            "seller_count",
            "is_interstate",
            "route_state_pair",
            "freight_ratio",
            "is_late",
            "delay_days",
        ):
            self.assertIn(col, combined)

    def test_03_gold_views_contract(self) -> None:
        views_sql = _strip_sql_comments(_read_text(SQL_DIR / "03_gold" / "03_views_handoff.sql")).lower()
        for view_name in (
            "gold.vw_orders_modeling_base",
            "gold.vw_monthly_delay_audit",
            "gold.vw_layer_reconciliation",
        ):
            self.assertIn(view_name, views_sql)
        self.assertIn("create or replace view", views_sql)
        self.assertIn("unapproved", views_sql)
        self.assertIn("'ok'", views_sql)
        self.assertIn("'mismatch'", views_sql)
        self.assertIn("order by", views_sql)

        _, projection = _extract_view_select_projection(views_sql, "gold.vw_orders_modeling_base")
        select_items = _split_top_level_select_items(projection)
        self.assertGreater(
            len(select_items),
            0,
            "gold.vw_orders_modeling_base projection must contain explicit select items",
        )
        wildcard_re = re.compile(
            r"^(?:(?:distinct|all)\s+)?(?:\*|(?:[a-z_][a-z0-9_]*\s*\.\s*)+\*)$",
            flags=re.IGNORECASE,
        )
        wildcard_items = [
            item
            for item in select_items
            if wildcard_re.match(
                re.sub(r"\s+as\s+[a-z_][a-z0-9_]*\s*$", "", item, flags=re.IGNORECASE).strip()
            )
        ]
        self.assertEqual(
            wildcard_items,
            [],
            f"gold.vw_orders_modeling_base projection must list explicit non-leaky columns, not * / .*: {wildcard_items}",
        )
        for forbidden_col in LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS:
            self.assertNotRegex(
                projection,
                rf"\b{re.escape(forbidden_col)}\b",
                f"Leaky/audit column {forbidden_col!r} must NOT appear in gold.vw_orders_modeling_base SELECT projection",
            )
        self.assertRegex(
            projection,
            r"\border_delivered_customer_date\b",
            "gold.vw_orders_modeling_base SELECT projection must include order_delivered_customer_date for PIT cutoff",
        )

    def test_04_dq_checks_uses_plpgsql_raise_exception(self) -> None:
        dq_sql = _strip_sql_comments(_read_text(SQL_DIR / "04_quality" / "01_dq_checks.sql")).lower()
        self.assertRegex(
            dq_sql,
            r"\bdo\s+\$[a-z0-9_]*\$",
            "Expected PL/pgSQL DO $$ (or tagged DO $tag$) block in 01_dq_checks.sql",
        )
        self.assertIn("raise exception", dq_sql)


class TestDownloadScriptMockCLI(unittest.TestCase):
    """Offline mocked-API & negative credential/CSV tests for `scripts/download_olist.py`."""

    def test_download_accepts_all_4_credential_modes_isolated(self) -> None:
        modes = ("kaggle_json", "access_token", "env_api_token", "env_user_key")
        for mode in modes:
            with self.subTest(auth_mode=mode), tempfile.TemporaryDirectory(prefix="dl_ok_") as tmp:
                tmp_path = Path(tmp)
                home_dir = tmp_path / "home"
                raw_dir = tmp_path / "raw"
                cwd_dir = tmp_path / "cwd"
                cwd_dir.mkdir(parents=True, exist_ok=True)
                kaggle_dir = home_dir / ".kaggle"
                kaggle_dir.mkdir(parents=True, exist_ok=True)

                extra_env: dict[str, str] = {}
                if mode == "kaggle_json":
                    (kaggle_dir / "kaggle.json").write_text(
                        '{"username": "testuser", "key": "testkey"}', encoding="utf-8"
                    )
                elif mode == "access_token":
                    (kaggle_dir / "access_token").write_text("tok_dummy_123456", encoding="utf-8")
                elif mode == "env_api_token":
                    extra_env["KAGGLE_API_TOKEN"] = "tok_env_123456"
                elif mode == "env_user_key":
                    extra_env["KAGGLE_USERNAME"] = "testuser"
                    extra_env["KAGGLE_KEY"] = "testkey"

                proc = run_download_with_mock_kaggle(
                    raw_dir=raw_dir,
                    home_dir=home_dir,
                    kaggle_env=extra_env,
                    mock_kaggle_pkg=True,
                    mock_mode="all_6",
                    cwd=cwd_dir,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Auth mode {mode} failed: stdout={proc.stdout}\nstderr={proc.stderr}",
                )
                for fname in REQUIRED_RAW_CSVS:
                    fpath = raw_dir / fname
                    self.assertTrue(fpath.is_file() and fpath.stat().st_size > 0, f"Missing {fname}")
                combined_out = (proc.stdout + "\n" + proc.stderr).lower()
                self.assertIn("olist_orders_dataset.csv", combined_out)

    def _assert_download_negative_exit(
        self,
        proc: subprocess.CompletedProcess[str],
        expected_tokens: tuple[str, ...],
        context: str,
    ) -> None:
        self.assertNotEqual(proc.returncode, 0, f"Expected non-zero exit ({context})")
        msg = (proc.stdout + "\n" + proc.stderr).lower()
        for bad_err in ("syntaxerror", "indentationerror", "can't open file", "no such file"):
            self.assertNotIn(bad_err, msg, f"Unexpected script/syntax error ({context}): {msg}")
        self.assertTrue(
            any(tok in msg for tok in expected_tokens),
            f"Expected diagnostic context {expected_tokens} ({context}), got: {msg}",
        )

    def test_download_fails_when_all_credentials_missing(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        with tempfile.TemporaryDirectory(prefix="dl_nocred_") as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "empty_home"
            raw_dir = tmp_path / "raw"
            cwd_dir = tmp_path / "cwd"
            home_dir.mkdir(parents=True, exist_ok=True)
            cwd_dir.mkdir(parents=True, exist_ok=True)

            proc = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                kaggle_env=None,
                mock_kaggle_pkg=False,
                cwd=cwd_dir,
            )
            self._assert_download_negative_exit(
                proc,
                ("kaggle", "cred", "manual", "token", "readme"),
                "missing credentials",
            )

    def test_download_fails_on_partial_username_or_empty_access_token(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        # Partial KAGGLE_USERNAME without KAGGLE_KEY
        with tempfile.TemporaryDirectory(prefix="dl_partial_") as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            raw_dir = tmp_path / "raw"
            cwd_dir = tmp_path / "cwd"
            home_dir.mkdir(parents=True, exist_ok=True)
            cwd_dir.mkdir(parents=True, exist_ok=True)

            proc = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                kaggle_env={"KAGGLE_USERNAME": "only_user"},
                mock_kaggle_pkg=True,
                cwd=cwd_dir,
            )
            self._assert_download_negative_exit(
                proc,
                ("kaggle", "cred", "manual", "token"),
                "partial KAGGLE_USERNAME without KAGGLE_KEY",
            )

        # Empty/whitespace access_token
        with tempfile.TemporaryDirectory(prefix="dl_emptytok_") as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            raw_dir = tmp_path / "raw"
            cwd_dir = tmp_path / "cwd"
            (home_dir / ".kaggle").mkdir(parents=True, exist_ok=True)
            cwd_dir.mkdir(parents=True, exist_ok=True)
            (home_dir / ".kaggle" / "access_token").write_text("   \n", encoding="utf-8")

            proc = run_download_with_mock_kaggle(
                raw_dir=raw_dir,
                home_dir=home_dir,
                kaggle_env=None,
                mock_kaggle_pkg=True,
                cwd=cwd_dir,
            )
            self._assert_download_negative_exit(
                proc,
                ("kaggle", "cred", "manual", "token"),
                "empty access_token",
            )

    def test_download_fails_when_csv_missing_or_zero_bytes(self) -> None:
        self.assertTrue((SCRIPTS_DIR / "download_olist.py").is_file(), "Missing scripts/download_olist.py")
        for mock_mode in ("missing_one", "empty_one"):
            with self.subTest(mock_mode=mock_mode), tempfile.TemporaryDirectory(prefix="dl_badcsv_") as tmp:
                tmp_path = Path(tmp)
                home_dir = tmp_path / "home"
                raw_dir = tmp_path / "raw"
                cwd_dir = tmp_path / "cwd"
                home_dir.mkdir(parents=True, exist_ok=True)
                cwd_dir.mkdir(parents=True, exist_ok=True)

                proc = run_download_with_mock_kaggle(
                    raw_dir=raw_dir,
                    home_dir=home_dir,
                    kaggle_env={"KAGGLE_API_TOKEN": "tok_valid"},
                    mock_kaggle_pkg=True,
                    mock_mode=mock_mode,
                    cwd=cwd_dir,
                )
                expected = ("missing", "invalid") if mock_mode == "missing_one" else ("empty", "invalid", "0 bytes")
                self._assert_download_negative_exit(proc, expected, f"mock_mode={mock_mode}")


class TestStaticDocumentationContracts(unittest.TestCase):
    """Static checks for `docs/data_dictionary.md` and `README.md`."""

    def test_data_dictionary_documents_all_relations_rules_and_no_leakage(self) -> None:
        doc = _read_text(DOCS_DIR / "data_dictionary.md")
        doc_lower = doc.lower()
        relations = (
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
        )
        for rel in relations:
            self.assertIn(rel, doc_lower, f"docs/data_dictionary.md missing {rel}")

        for reason in EXCLUSION_REASONS_HIERARCHY:
            self.assertIn(reason, doc_lower, f"docs/data_dictionary.md missing exclusion_reason {reason}")

        for keyword in (
            "has_carrier_date_anomaly",
            "primary_seller_id",
            "is_interstate",
            "route_state_pair",
            "freight_ratio",
            "order_delivered_customer_date",
            "bronze_ingestion_log",
        ):
            self.assertIn(keyword, doc_lower, f"docs/data_dictionary.md missing {keyword}")

        for region in ("N", "NE", "CO", "SE", "S"):
            self.assertIn(region, doc)

    def test_readme_documents_repro_steps_kaggle_auth_and_manual_fallback(self) -> None:
        readme = _read_text(REPO_ROOT / "README.md").lower()
        for token in (
            "docker compose",
            "download_olist.py",
            "run_pipeline.py",
            "export_gold_handoff.py",
            "kaggle.json",
            "access_token",
            "kaggle_api_token",
            "kaggle_username",
            "data/raw",
            "manual",
        ):
            self.assertIn(token, readme, f"README.md missing required token/instruction: {token!r}")
