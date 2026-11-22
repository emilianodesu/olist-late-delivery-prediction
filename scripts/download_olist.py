#!/usr/bin/env python3
"""Download and verify the Olist Brazilian E-Commerce dataset from Kaggle."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_SLUG = "olistbr/brazilian-ecommerce"
ZIP_FILENAME = "brazilian-ecommerce.zip"

REQUIRED_FILES: tuple[str, ...] = (
    "olist_orders_dataset.csv",
    "olist_order_items_dataset.csv",
    "olist_products_dataset.csv",
    "olist_sellers_dataset.csv",
    "olist_customers_dataset.csv",
    "product_category_name_translation.csv",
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


def resolve_raw_dir(cli_raw_dir: str | None) -> Path:
    """Resolve target raw data directory from CLI flag, env var, or repo default."""
    if cli_raw_dir and cli_raw_dir.strip():
        return Path(cli_raw_dir.strip()).expanduser().resolve()
    env_raw_dir = os.getenv("DATA_RAW_DIR", "").strip()
    if env_raw_dir:
        return Path(env_raw_dir).expanduser().resolve()
    return (REPO_ROOT / "data" / "raw").resolve()


def validate_csv_file(csv_path: Path) -> tuple[bool, int, str]:
    """Check that csv_path exists, is non-empty, and has a header + >=1 data row."""
    if not csv_path.is_file():
        return False, 0, "missing"

    try:
        size_bytes = csv_path.stat().st_size
    except OSError as exc:
        return False, 0, f"stat error: {exc}"

    if size_bytes <= 0:
        return False, size_bytes, "empty file (0 bytes)"

    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header or not any(cell.strip() for cell in header):
                return False, size_bytes, "missing or empty header row"

            data_row = None
            for row in reader:
                if row and any(cell.strip() for cell in row):
                    data_row = row
                    break
            if data_row is None:
                return False, size_bytes, "header only (no data rows)"
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return False, size_bytes, f"invalid CSV ({exc})"

    return True, size_bytes, "ok"


def verify_required_files(raw_dir: Path) -> tuple[bool, list[tuple[str, bool, int, str]]]:
    """Verify all 6 required Olist CSV files in raw_dir."""
    results: list[tuple[str, bool, int, str]] = []
    all_ok = True
    for filename in REQUIRED_FILES:
        ok, size_bytes, reason = validate_csv_file(raw_dir / filename)
        results.append((filename, ok, size_bytes, reason))
        if not ok:
            all_ok = False
    return all_ok, results


def format_size(size_bytes: int) -> str:
    """Format byte size with MiB equivalent."""
    mib = size_bytes / (1024 * 1024)
    return f"{size_bytes:,} bytes ({mib:.2f} MiB)"


def print_verification_report(raw_dir: Path, results: list[tuple[str, bool, int, str]]) -> None:
    """Print per-file verification status and disk sizes."""
    print(f"Verification target directory: {raw_dir}")
    for filename, ok, size_bytes, reason in results:
        if ok:
            print(f"  [OK]      {filename:<42} {format_size(size_bytes)}")
        else:
            print(f"  [INVALID] {filename:<42} {reason}")


def print_manual_fallback(raw_dir: Path) -> None:
    """Print manual download instructions on credential/download/verification failure."""
    print("\nManual fallback instructions:", file=sys.stderr)
    print(
        f"  1. Download the dataset archive manually from:\n"
        f"     https://www.kaggle.com/datasets/{DATASET_SLUG}",
        file=sys.stderr,
    )
    print(f"  2. Extract the CSV files into:\n     {raw_dir}", file=sys.stderr)
    print("  3. Ensure these 6 required CSVs are present and non-empty:", file=sys.stderr)
    for filename in REQUIRED_FILES:
        print(f"     - {filename}", file=sys.stderr)
    print(
        "  4. Verify locally without Kaggle credentials by running:\n"
        f"     .venv/bin/python scripts/download_olist.py --verify-only --raw-dir \"{raw_dir}\"",
        file=sys.stderr,
    )


def _read_valid_kaggle_json(path: Path) -> bool:
    """Return True if path is a valid kaggle.json with non-empty username and key."""
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    raw_username = data.get("username")
    raw_key = data.get("key")
    if not isinstance(raw_username, str) or not isinstance(raw_key, str):
        return False
    return bool(raw_username.strip() and raw_key.strip())


def _read_nonempty_token(path: Path) -> str | None:
    """Return stripped token string if path is a readable non-empty token file."""
    if not path.is_file():
        return None
    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return token or None


def discover_kaggle_credentials() -> tuple[str | None, str | None]:
    """Discover Kaggle credentials without ever logging or printing secret values.

    Returns (source_label, token_to_export_if_needed).
    """
    if os.getenv("KAGGLE_API_TOKEN", "").strip():
        return "env:KAGGLE_API_TOKEN", None

    if os.getenv("KAGGLE_USERNAME", "").strip() and os.getenv("KAGGLE_KEY", "").strip():
        return "env:KAGGLE_USERNAME+KAGGLE_KEY", None

    config_dir_env = os.getenv("KAGGLE_CONFIG_DIR", "").strip()
    home_kaggle_dir = Path.home() / ".kaggle"
    candidate_dirs: list[Path] = []
    if config_dir_env:
        candidate_dirs.append(Path(config_dir_env).expanduser())
    if home_kaggle_dir not in candidate_dirs:
        candidate_dirs.append(home_kaggle_dir)

    for directory in candidate_dirs:
        if _read_valid_kaggle_json(directory / "kaggle.json"):
            return f"file:{directory / 'kaggle.json'}", None

    token_candidates: list[Path] = []
    if config_dir_env:
        custom_dir = Path(config_dir_env).expanduser()
        token_candidates.extend(
            [
                custom_dir / "access_token",
                custom_dir / "access_token.txt",
            ]
        )
    token_candidates.extend(
        [
            home_kaggle_dir / "access_token",
            home_kaggle_dir / "access_token.txt",
        ]
    )

    for token_path in token_candidates:
        token = _read_nonempty_token(token_path)
        if token is not None:
            return f"file:{token_path}", token

    return None, None


def download_dataset(raw_dir: Path, force: bool, token_to_export: str | None) -> None:
    """Lazy-import Kaggle SDK, authenticate, download, and unzip dataset."""
    if token_to_export and not os.getenv("KAGGLE_API_TOKEN", "").strip():
        os.environ["KAGGLE_API_TOKEN"] = token_to_export

    raw_dir.mkdir(parents=True, exist_ok=True)

    # Lazy import only after dotenv, CLI parsing, skip/verify checks, and credential discovery.
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    api.dataset_download_files(
        DATASET_SLUG,
        path=str(raw_dir),
        force=force,
        quiet=False,
        unzip=True,
    )

    zip_path = raw_dir / ZIP_FILENAME
    if zip_path.is_file():
        zip_path.unlink()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download and verify the 6 required Olist CSV files from Kaggle."
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify the 6 required CSVs in DATA_RAW_DIR without authenticating or downloading.",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip Kaggle download if all 6 required CSVs are already valid in DATA_RAW_DIR.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-download from Kaggle even if files already exist.",
    )
    parser.add_argument(
        "--raw-dir",
        type=str,
        default=None,
        help="Override target raw directory (defaults to DATA_RAW_DIR or <repo_root>/data/raw).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_environment()
    args = parse_args(argv)
    raw_dir = resolve_raw_dir(args.raw_dir)

    if args.verify_only:
        all_ok, results = verify_required_files(raw_dir)
        print_verification_report(raw_dir, results)
        if not all_ok:
            print(
                "\nError: One or more required Olist CSV files are missing or invalid.",
                file=sys.stderr,
            )
            print_manual_fallback(raw_dir)
            return 1
        print("\nAll 6 required Olist CSV files verified successfully.")
        return 0

    if args.skip_existing and not args.force:
        all_ok, results = verify_required_files(raw_dir)
        if all_ok:
            print(
                f"All 6 required Olist CSVs already present and valid in {raw_dir}; "
                "skipping download (use --force to re-download)."
            )
            print_verification_report(raw_dir, results)
            return 0

    cred_source, token_to_export = discover_kaggle_credentials()
    if cred_source is None:
        print(
            "Error: No valid Kaggle credentials found. Checked KAGGLE_API_TOKEN, "
            "KAGGLE_USERNAME+KAGGLE_KEY, KAGGLE_CONFIG_DIR/kaggle.json, "
            "~/.kaggle/kaggle.json, and access_token files.",
            file=sys.stderr,
        )
        print_manual_fallback(raw_dir)
        return 1

    print(f"Kaggle credentials discovered via {cred_source}.")
    print(f"Downloading '{DATASET_SLUG}' into {raw_dir} ...")

    try:
        download_dataset(raw_dir=raw_dir, force=args.force, token_to_export=token_to_export)
    except (SystemExit, Exception) as exc:
        print(
            f"\nError: Kaggle download failed ({type(exc).__name__}: {exc}).",
            file=sys.stderr,
        )
        print_manual_fallback(raw_dir)
        return 1

    all_ok, results = verify_required_files(raw_dir)
    print_verification_report(raw_dir, results)
    if not all_ok:
        print(
            "\nError: Download completed, but one or more required Olist CSV files are missing or invalid.",
            file=sys.stderr,
        )
        print_manual_fallback(raw_dir)
        return 1

    print("\nDownload and verification of all 6 required Olist CSV files completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
