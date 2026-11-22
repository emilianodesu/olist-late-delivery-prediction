"""Deterministic synthetic 6-CSV Olist fixture builders (pure stdlib).

Covers all Olist CSV quirks (UTF-8 BOM, `product_name_lenght`/`product_description_lenght`
typos, `.0` float-formatted integers, 4-digit zip codes, quoted commas/apostrophes,
untranslated/NULL categories, NULL/0 product measures, all 27 IBGE UFs, all 9
`exclusion_reason` values and precedence overlaps, `has_carrier_date_anomaly`,
same-day/next-day/early target boundaries, `total_price=0` `freight_ratio`,
multi-seller tie-breaking, and multi-month point-in-time cohorts).
"""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
from typing import Any

from tests.helpers import IBGE_UF_TO_REGION

CSV_HEADERS: dict[str, list[str]] = {
    "olist_orders_dataset.csv": [
        "order_id",
        "customer_id",
        "order_status",
        "order_purchase_timestamp",
        "order_approved_at",
        "order_delivered_carrier_date",
        "order_delivered_customer_date",
        "order_estimated_delivery_date",
    ],
    "olist_order_items_dataset.csv": [
        "order_id",
        "order_item_id",
        "product_id",
        "seller_id",
        "shipping_limit_date",
        "price",
        "freight_value",
    ],
    "olist_products_dataset.csv": [
        "product_id",
        "product_category_name",
        "product_name_lenght",
        "product_description_lenght",
        "product_photos_qty",
        "product_weight_g",
        "product_length_cm",
        "product_height_cm",
        "product_width_cm",
    ],
    "olist_sellers_dataset.csv": [
        "seller_id",
        "seller_zip_code_prefix",
        "seller_city",
        "seller_state",
    ],
    "olist_customers_dataset.csv": [
        "customer_id",
        "customer_unique_id",
        "customer_zip_code_prefix",
        "customer_city",
        "customer_state",
    ],
    "product_category_name_translation.csv": [
        "product_category_name",
        "product_category_name_english",
    ],
}


class OlistFixtureBuilder:
    """In-memory builder for the 6 required Olist raw CSV files."""

    def __init__(self, bom_files: set[str] | None = None) -> None:
        self.customers: list[list[str]] = []
        self.sellers: list[list[str]] = []
        self.products: list[list[str]] = []
        self.category_translations: list[list[str]] = []
        self.orders: list[list[str]] = []
        self.order_items: list[list[str]] = []
        self.bom_files: set[str] = (
            {"product_category_name_translation.csv"}
            if bom_files is None
            else set(bom_files)
        )

    def add_customer(
        self,
        customer_id: str,
        customer_unique_id: str | None = None,
        zip_prefix: str = "01001",
        city: str = "sao paulo",
        state: str = "SP",
    ) -> None:
        self.customers.append(
            [
                customer_id,
                customer_unique_id or f"uniq_{customer_id}",
                zip_prefix,
                city,
                state,
            ]
        )

    def add_seller(
        self,
        seller_id: str,
        zip_prefix: str = "01001",
        city: str = "sao paulo",
        state: str = "SP",
    ) -> None:
        self.sellers.append([seller_id, zip_prefix, city, state])

    def add_product(
        self,
        product_id: str,
        category_name: str = "cama_mesa_banho",
        name_lenght: str = "40.0",
        description_lenght: str = "287.0",
        photos_qty: str = "1.0",
        weight_g: str = "500.0",
        length_cm: str = "20.0",
        height_cm: str = "10.0",
        width_cm: str = "15.0",
    ) -> None:
        self.products.append(
            [
                product_id,
                category_name,
                name_lenght,
                description_lenght,
                photos_qty,
                weight_g,
                length_cm,
                height_cm,
                width_cm,
            ]
        )

    def add_category_translation(self, pt_name: str, en_name: str) -> None:
        self.category_translations.append([pt_name, en_name])

    def add_order(
        self,
        order_id: str,
        customer_id: str,
        order_status: str = "delivered",
        purchase_ts: str = "2018-01-10 10:00:00",
        approved_at: str = "2018-01-10 11:00:00",
        delivered_carrier: str = "2018-01-11 10:00:00",
        delivered_customer: str = "2018-01-15 10:00:00",
        estimated_delivery: str = "2018-01-20 00:00:00",
    ) -> None:
        self.orders.append(
            [
                order_id,
                customer_id,
                order_status,
                purchase_ts,
                approved_at,
                delivered_carrier,
                delivered_customer,
                estimated_delivery,
            ]
        )

    def add_order_item(
        self,
        order_id: str,
        order_item_id: str | int,
        product_id: str,
        seller_id: str,
        shipping_limit_date: str = "2018-01-12 10:00:00",
        price: str = "100.00",
        freight_value: str = "15.00",
    ) -> None:
        self.order_items.append(
            [
                order_id,
                str(order_item_id),
                product_id,
                seller_id,
                shipping_limit_date,
                price,
                freight_value,
            ]
        )

    def _dataset_rows(self) -> dict[str, list[list[str]]]:
        return {
            "olist_orders_dataset.csv": self.orders,
            "olist_order_items_dataset.csv": self.order_items,
            "olist_products_dataset.csv": self.products,
            "olist_sellers_dataset.csv": self.sellers,
            "olist_customers_dataset.csv": self.customers,
            "product_category_name_translation.csv": self.category_translations,
        }

    def row_counts(self) -> dict[str, int]:
        """Return expected row count per CSV filename."""
        return {fname: len(rows) for fname, rows in self._dataset_rows().items()}

    def write_to_dir(self, target_dir: Path) -> dict[str, dict[str, Any]]:
        """Write all 6 RFC-4180 CSVs (with optional UTF-8 BOM) and compute raw SHA-256 digests."""
        target_dir.mkdir(parents=True, exist_ok=True)
        manifest: dict[str, dict[str, Any]] = {}
        for filename, rows in self._dataset_rows().items():
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            writer.writerow(CSV_HEADERS[filename])
            writer.writerows(rows)
            raw_bytes = buf.getvalue().encode("utf-8")
            if filename in self.bom_files:
                raw_bytes = b"\xef\xbb\xbf" + raw_bytes
            fpath = target_dir / filename
            fpath.write_bytes(raw_bytes)
            manifest[filename] = {
                "path": fpath,
                "row_count": len(rows),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "bytes": len(raw_bytes),
            }
        return manifest


def build_happy_path_fixture() -> OlistFixtureBuilder:
    """Small, clean baseline fixture for Tier 1 feature coverage."""
    fb = OlistFixtureBuilder()

    fb.add_category_translation("cama_mesa_banho", "bed_bath_table")
    fb.add_category_translation("beleza_saude", "health_beauty")
    fb.add_category_translation("esporte_lazer", "sports_leisure")

    # Customers across 5 regions (SE, NE, CO, S + shared SP location with seller)
    fb.add_customer("cust_hp_1", "uniq_hp_1", "01001", "sao paulo", "SP")
    fb.add_customer("cust_hp_2", "uniq_hp_2", "20040", "rio de janeiro", "RJ")
    fb.add_customer("cust_hp_3", "uniq_hp_3", "40010", "salvador", "BA")
    fb.add_customer("cust_hp_4", "uniq_hp_4", "70040", "brasilia", "DF")
    fb.add_customer("cust_hp_5", "uniq_hp_5", "90010", "porto alegre", "RS")

    # Sellers including shared SP location + AM (North) + MG (SE)
    fb.add_seller("sel_hp_1", "01001", "sao paulo", "SP")
    fb.add_seller("sel_hp_2", "30110", "belo horizonte", "MG")
    fb.add_seller("sel_hp_3", "69005", "manaus", "AM")

    # Products with Kaggle-style `.0` float-strings
    fb.add_product("prod_hp_1", "cama_mesa_banho", "30.0", "120.0", "2.0", "500.0", "20.0", "10.0", "15.0")
    fb.add_product("prod_hp_2", "beleza_saude", "25.0", "200.0", "1.0", "300.0", "10.0", "10.0", "10.0")
    fb.add_product("prod_hp_3", "esporte_lazer", "45.0", "350.0", "3.0", "1000.0", "30.0", "20.0", "10.0")

    # Order 1: intrastate SP->SP, single item, on-time (-2 days)
    fb.add_order(
        "ord_hp_1",
        "cust_hp_1",
        "delivered",
        "2018-01-05 10:00:00",
        "2018-01-05 12:00:00",
        "2018-01-06 10:00:00",
        "2018-01-10 14:00:00",
        "2018-01-12 00:00:00",
    )
    fb.add_order_item("ord_hp_1", 1, "prod_hp_1", "sel_hp_1", "2018-01-08 12:00:00", "100.00", "15.00")

    # Order 2: 3-item single-seller MG->RJ, late (+2 days)
    fb.add_order(
        "ord_hp_2",
        "cust_hp_2",
        "delivered",
        "2018-01-10 08:00:00",
        "2018-01-10 09:30:00",
        "2018-01-11 10:00:00",
        "2018-01-22 15:00:00",
        "2018-01-20 00:00:00",
    )
    fb.add_order_item("ord_hp_2", 1, "prod_hp_1", "sel_hp_2", "2018-01-13 09:30:00", "50.00", "10.00")
    fb.add_order_item("ord_hp_2", 2, "prod_hp_2", "sel_hp_2", "2018-01-13 09:30:00", "70.00", "12.00")
    fb.add_order_item("ord_hp_2", 3, "prod_hp_3", "sel_hp_2", "2018-01-13 09:30:00", "80.00", "18.00")

    # Order 3: multi-seller (sel_hp_2 120.00 beats sel_hp_1 80.00), BA (NE) customer, on-time (-1 day)
    fb.add_order(
        "ord_hp_3",
        "cust_hp_3",
        "delivered",
        "2018-02-01 14:00:00",
        "2018-02-01 16:00:00",
        "2018-02-02 10:00:00",
        "2018-02-14 10:00:00",
        "2018-02-15 00:00:00",
    )
    fb.add_order_item("ord_hp_3", 1, "prod_hp_1", "sel_hp_1", "2018-02-04 16:00:00", "80.00", "10.00")
    fb.add_order_item("ord_hp_3", 2, "prod_hp_3", "sel_hp_2", "2018-02-04 16:00:00", "120.00", "20.00")

    # Order 4: AM (N) -> DF (CO), late (+3 days)
    fb.add_order(
        "ord_hp_4",
        "cust_hp_4",
        "delivered",
        "2018-02-05 09:00:00",
        "2018-02-05 11:00:00",
        "2018-02-06 09:00:00",
        "2018-02-23 18:00:00",
        "2018-02-20 00:00:00",
    )
    fb.add_order_item("ord_hp_4", 1, "prod_hp_2", "sel_hp_3", "2018-02-08 11:00:00", "200.00", "25.00")

    # Order 5: SP (SE) -> RS (S), on-time (-3 days)
    fb.add_order(
        "ord_hp_5",
        "cust_hp_5",
        "delivered",
        "2018-02-10 10:00:00",
        "2018-02-10 10:30:00",
        "2018-02-12 08:00:00",
        "2018-02-17 12:00:00",
        "2018-02-20 00:00:00",
    )
    fb.add_order_item("ord_hp_5", 1, "prod_hp_1", "sel_hp_1", "2018-02-13 10:30:00", "60.00", "12.00")

    return fb


def build_boundary_fixture() -> OlistFixtureBuilder:
    """Comprehensive boundary, corner, and cross-feature fixture for Tier 2 & Tier 3."""
    fb = OlistFixtureBuilder(bom_files={"product_category_name_translation.csv"})

    fb.add_category_translation("cama_mesa_banho", "bed_bath_table")
    fb.add_category_translation("relogios_presentes", "watches_gifts")

    # Products: float-strings, NULL dims/empty category, untranslated categories + 0 weight
    fb.add_product("prod_float", "cama_mesa_banho", "40.0", "287.0", "1.0", "500.0", "20.0", "10.0", "15.0")
    fb.add_product("prod_null_dims", "", "   ", "", "", "", "", "", "")
    fb.add_product("prod_untranslated", "pc_gamer", "20.0", "100.0", "1.0", "0.0", "10.0", "10.0", "10.0")
    fb.add_product(
        "prod_untranslated_2",
        "portateis_cozinha_e_preparadores_de_alimentos",
        "15.0",
        "80.0",
        "1.0",
        "100.0",
        "10",
        "10",
        "10",
    )

    # Customers: 4-digit zip, quoted commas/apostrophes/whitespace, shared location
    fb.add_customer("cust_zip4", "uniq_zip4", "1234", "  Sao   Jose, d'Oeste  ", " sp ")
    fb.add_customer("cust_zip_lead0", "uniq_lead0", "01001", "sao paulo", "sp")
    fb.add_customer("cust_df", "uniq_df", "70040", "brasilia", "df")

    # All 27 IBGE UFs via dedicated customers
    for idx, uf in enumerate(sorted(IBGE_UF_TO_REGION.keys()), start=1):
        fb.add_customer(
            f"cust_uf_{uf}",
            f"uniq_uf_{uf}",
            f"{1000 + idx:05d}",
            f"cidade {uf.lower()}",
            uf.lower(),
        )

    # Sellers: shared location, quoted/comma cities, multi-seller tie-breaking & routing
    fb.add_seller("sel_shared_loc", "01001", "  SAO   Paulo  ", "SP")
    fb.add_seller("sel_quoted", "04195", "santa barbara d'oeste", "SP")
    fb.add_seller("sel_comma", "20040", "rio de janeiro, brasil", "RJ")
    fb.add_seller("sel_tie_a", "01310", "sao paulo", "SP")
    fb.add_seller("sel_tie_b", "22041", "rio de janeiro", "RJ")
    fb.add_seller("sel_tie_z", "30130", "belo horizonte", "MG")
    fb.add_seller("sel_rj_1", "20010", "rio de janeiro", "RJ")
    fb.add_seller("sel_rj_2", "20020", "rio de janeiro", "RJ")
    fb.add_seller("sel_sp_2", "01415", "sao paulo", "SP")

    # --- 1) Evaluable orders across all 27 IBGE UFs (also exercises zip/city cleaning on cust_uf_*) ---
    for idx, uf in enumerate(sorted(IBGE_UF_TO_REGION.keys()), start=1):
        oid = f"ord_uf_{uf}"
        day = 1 + (idx % 20)
        fb.add_order(
            oid,
            f"cust_uf_{uf}",
            "delivered",
            f"2018-01-{day:02d} 09:00:00",
            f"2018-01-{day:02d} 10:00:00",
            f"2018-01-{day + 1:02d} 10:00:00",
            f"2018-01-{day + 4:02d} 10:00:00",
            f"2018-01-{day + 6:02d} 00:00:00",
        )
        fb.add_order_item(oid, 1, "prod_float", "sel_shared_loc", f"2018-01-{day + 2:02d} 10:00:00", "40.00", "10.00")

    # --- 2) All 9 exclusion_reason values + precedence overlaps ---
    # 2a. not_approved (beats no_items & not_delivered_status)
    fb.add_order(
        "ord_excl_not_approved",
        "cust_zip_lead0",
        "canceled",
        "2018-02-01 10:00:00",
        "",
        "",
        "",
        "2018-02-15 00:00:00",
    )
    # 2b. not_approved even when delivered with items
    fb.add_order(
        "ord_excl_not_approved_delivered",
        "cust_zip_lead0",
        "delivered",
        "2018-02-02 10:00:00",
        "   ",
        "2018-02-03 10:00:00",
        "2018-02-08 10:00:00",
        "2018-02-15 00:00:00",
    )
    fb.add_order_item("ord_excl_not_approved_delivered", 1, "prod_float", "sel_shared_loc", "2018-02-04 10:00:00", "50.00", "10.00")

    # 2c. no_items + canceled (no_items beats not_delivered_status)
    fb.add_order(
        "ord_excl_no_items_canceled",
        "cust_zip_lead0",
        "canceled",
        "2018-02-03 10:00:00",
        "2018-02-03 11:00:00",
        "",
        "",
        "2018-02-15 00:00:00",
    )
    # 2d. no_items + delivered
    fb.add_order(
        "ord_excl_no_items_delivered",
        "cust_zip_lead0",
        "delivered",
        "2018-02-04 10:00:00",
        "2018-02-04 11:00:00",
        "2018-02-05 10:00:00",
        "2018-02-10 10:00:00",
        "2018-02-15 00:00:00",
    )

    # 2e. not_delivered_status (beats missing_delivery_date)
    fb.add_order(
        "ord_excl_not_delivered_shipped",
        "cust_zip_lead0",
        "shipped",
        "2018-02-05 10:00:00",
        "2018-02-05 11:00:00",
        "2018-02-06 10:00:00",
        "",
        "2018-02-20 00:00:00",
    )
    fb.add_order_item("ord_excl_not_delivered_shipped", 1, "prod_float", "sel_shared_loc", "2018-02-07 11:00:00", "60.00", "12.00")

    # 2f. missing_delivery_date (beats missing_estimated_date)
    fb.add_order(
        "ord_excl_missing_delivery",
        "cust_zip_lead0",
        "delivered",
        "2018-02-06 10:00:00",
        "2018-02-06 11:00:00",
        "2018-02-07 10:00:00",
        "",
        "",
    )
    fb.add_order_item("ord_excl_missing_delivery", 1, "prod_float", "sel_shared_loc", "2018-02-08 11:00:00", "65.00", "12.00")

    # 2g. missing_estimated_date (requires silver.orders.order_estimated_delivery_date nullable)
    fb.add_order(
        "ord_excl_missing_estimated",
        "cust_zip_lead0",
        "delivered",
        "2018-02-07 10:00:00",
        "2018-02-07 11:00:00",
        "2018-02-08 10:00:00",
        "2018-02-12 10:00:00",
        "",
    )
    fb.add_order_item("ord_excl_missing_estimated", 1, "prod_float", "sel_shared_loc", "2018-02-09 11:00:00", "70.00", "12.00")

    # 2h. impossible_seq_approved_before_purchase (beats delivered_before_approved)
    fb.add_order(
        "ord_excl_seq_app_before_purch",
        "cust_zip_lead0",
        "delivered",
        "2018-02-10 12:00:00",
        "2018-02-10 10:00:00",
        "2018-02-09 10:00:00",
        "2018-02-09 15:00:00",
        "2018-02-20 00:00:00",
    )
    fb.add_order_item("ord_excl_seq_app_before_purch", 1, "prod_float", "sel_shared_loc", "2018-02-12 10:00:00", "75.00", "12.00")

    # 2i. impossible_seq_delivered_before_approved (beats estimated_before_approved)
    fb.add_order(
        "ord_excl_seq_deliv_before_app",
        "cust_zip_lead0",
        "delivered",
        "2018-02-11 10:00:00",
        "2018-02-11 12:00:00",
        "2018-02-11 08:00:00",
        "2018-02-11 09:00:00",
        "2018-02-10 00:00:00",
    )
    fb.add_order_item("ord_excl_seq_deliv_before_app", 1, "prod_float", "sel_shared_loc", "2018-02-13 12:00:00", "80.00", "12.00")

    # 2j. impossible_seq_estimated_before_approved
    fb.add_order(
        "ord_excl_seq_est_before_app",
        "cust_zip_lead0",
        "delivered",
        "2018-02-12 10:00:00",
        "2018-02-12 12:00:00",
        "2018-02-13 10:00:00",
        "2018-02-15 10:00:00",
        "2018-02-11 00:00:00",
    )
    fb.add_order_item("ord_excl_seq_est_before_app", 1, "prod_float", "sel_shared_loc", "2018-02-14 12:00:00", "85.00", "12.00")

    # --- 3) Carrier date anomalies (non-excluding -> is_evaluable=TRUE) ---
    fb.add_order(
        "ord_anom_carrier_lt_app",
        "cust_zip4",
        "delivered",
        "2018-03-01 08:00:00",
        "2018-03-01 12:00:00",
        "2018-03-01 09:00:00",  # carrier < approved
        "2018-03-05 10:00:00",
        "2018-03-10 00:00:00",
    )
    fb.add_order_item("ord_anom_carrier_lt_app", "1.0", "prod_float", "sel_quoted", "2018-03-03 12:00:00", "90.00", "10.00")

    fb.add_order(
        "ord_anom_deliv_lt_carrier",
        "cust_zip4",
        "delivered",
        "2018-03-02 08:00:00",
        "2018-03-02 10:00:00",
        "2018-03-06 10:00:00",  # carrier > delivered
        "2018-03-05 10:00:00",
        "2018-03-10 00:00:00",
    )
    fb.add_order_item("ord_anom_deliv_lt_carrier", 1, "prod_float", "sel_comma", "2018-03-04 10:00:00", "95.00", "10.00")

    fb.add_order(
        "ord_anom_carrier_null",
        "cust_zip_lead0",
        "delivered",
        "2018-03-03 08:00:00",
        "2018-03-03 10:00:00",
        "",  # carrier NULL
        "2018-03-06 10:00:00",
        "2018-03-10 00:00:00",
    )
    fb.add_order_item("ord_anom_carrier_null", 1, "prod_float", "sel_shared_loc", "2018-03-05 10:00:00", "99.00", "10.00")

    fb.add_order(
        "ord_clean_carrier",
        "cust_zip_lead0",
        "delivered",
        "2018-03-04 08:00:00",
        "2018-03-04 10:00:00",
        "2018-03-05 10:00:00",
        "2018-03-07 10:00:00",
        "2018-03-10 00:00:00",
    )
    fb.add_order_item("ord_clean_carrier", 1, "prod_float", "sel_shared_loc", "2018-03-06 10:00:00", "100.00", "10.00")

    # --- 4) Target & ratio boundaries ---
    fb.add_order(
        "ord_sameday_ontime",
        "cust_zip_lead0",
        "delivered",
        "2018-03-05 08:00:00",
        "2018-03-05 09:00:00",
        "2018-03-06 09:00:00",
        "2018-03-10 23:59:59",
        "2018-03-10 00:00:00",
    )
    fb.add_order_item("ord_sameday_ontime", 1, "prod_float", "sel_shared_loc", "2018-03-07 09:00:00", "45.00", "5.00")

    fb.add_order(
        "ord_nextday_late",
        "cust_zip_lead0",
        "delivered",
        "2018-03-05 10:00:00",
        "2018-03-05 11:00:00",
        "2018-03-06 11:00:00",
        "2018-03-11 00:00:01",
        "2018-03-10 23:59:59",
    )
    fb.add_order_item("ord_nextday_late", 1, "prod_float", "sel_shared_loc", "2018-03-07 11:00:00", "55.00", "5.00")

    fb.add_order(
        "ord_early",
        "cust_zip_lead0",
        "delivered",
        "2018-03-06 10:00:00",
        "2018-03-06 11:00:00",
        "2018-03-07 11:00:00",
        "2018-03-12 12:00:00",
        "2018-03-15 00:00:00",
    )
    fb.add_order_item("ord_early", 1, "prod_float", "sel_shared_loc", "2018-03-08 11:00:00", "65.00", "5.00")

    fb.add_order(
        "ord_zero_promised",
        "cust_zip_lead0",
        "delivered",
        "2018-03-10 10:00:00",
        "2018-03-10 10:00:00",  # approval_delay_hours = 0.00
        "2018-03-10 12:00:00",
        "2018-03-10 18:00:00",
        "2018-03-10 23:59:59",  # promised_days_from_approval = 0
    )
    fb.add_order_item("ord_zero_promised", 1, "prod_float", "sel_shared_loc", "2018-03-11 10:00:00", "35.00", "5.00")

    fb.add_order(
        "ord_price_zero",
        "cust_zip_lead0",
        "delivered",
        "2018-03-11 10:00:00",
        "2018-03-11 11:00:00",
        "2018-03-12 11:00:00",
        "2018-03-14 11:00:00",
        "2018-03-16 00:00:00",
    )
    fb.add_order_item("ord_price_zero", 1, "prod_float", "sel_shared_loc", "2018-03-13 11:00:00", "0.00", "15.00")

    fb.add_order(
        "ord_price_freight_zero",
        "cust_zip_lead0",
        "delivered",
        "2018-03-12 10:00:00",
        "2018-03-12 11:00:00",
        "2018-03-13 11:00:00",
        "2018-03-14 11:00:00",
        "2018-03-16 00:00:00",
    )
    fb.add_order_item("ord_price_freight_zero", 1, "prod_float", "sel_shared_loc", "2018-03-14 11:00:00", "0.00", "0.00")

    # NULL product dims & untranslated categories
    fb.add_order(
        "ord_null_dims",
        "cust_zip_lead0",
        "delivered",
        "2018-03-13 10:00:00",
        "2018-03-13 11:00:00",
        "2018-03-14 11:00:00",
        "2018-03-16 11:00:00",
        "2018-03-18 00:00:00",
    )
    fb.add_order_item("ord_null_dims", 1, "prod_null_dims", "sel_shared_loc", "2018-03-15 11:00:00", "30.00", "8.00")
    fb.add_order_item("ord_null_dims", 2, "prod_null_dims", "sel_shared_loc", "2018-03-15 11:00:00", "20.00", "4.00")

    fb.add_order(
        "ord_untranslated_prod",
        "cust_zip_lead0",
        "delivered",
        "2018-03-14 10:00:00",
        "2018-03-14 11:00:00",
        "2018-03-15 11:00:00",
        "2018-03-17 11:00:00",
        "2018-03-20 00:00:00",
    )
    fb.add_order_item("ord_untranslated_prod", 1, "prod_untranslated", "sel_shared_loc", "2018-03-16 11:00:00", "40.00", "8.00")
    fb.add_order_item("ord_untranslated_prod", 2, "prod_untranslated_2", "sel_shared_loc", "2018-03-16 11:00:00", "20.00", "4.00")

    # Dynamic dim_date bounds (outside 2017-2018)
    fb.add_order(
        "ord_dynamic_date_2016",
        "cust_zip_lead0",
        "delivered",
        "2016-09-01 08:00:00",
        "2016-09-01 09:00:00",
        "2016-09-02 09:00:00",
        "2016-09-05 09:00:00",
        "2016-09-10 00:00:00",
    )
    fb.add_order_item("ord_dynamic_date_2016", 1, "prod_float", "sel_shared_loc", "2016-09-03 09:00:00", "25.00", "5.00")

    fb.add_order(
        "ord_dynamic_date_2025",
        "cust_zip_lead0",
        "delivered",
        "2025-12-28 08:00:00",
        "2025-12-28 09:00:00",
        "2025-12-29 09:00:00",
        "2025-12-30 09:00:00",
        "2025-12-31 00:00:00",
    )
    fb.add_order_item("ord_dynamic_date_2025", 1, "prod_float", "sel_shared_loc", "2025-12-29 12:00:00", "25.00", "5.00")

    # --- 5) Multi-seller & routing scenarios ---
    # 5a. Exact SUM(price) tie: sel_tie_a (50+50=100) vs sel_tie_b (100) -> sel_tie_a wins
    fb.add_order(
        "ord_ms_tie",
        "cust_zip_lead0",
        "delivered",
        "2018-03-16 09:00:00",
        "2018-03-16 10:00:00",
        "2018-03-17 10:00:00",
        "2018-03-20 23:59:59",
        "2018-03-20 00:00:00",
    )
    fb.add_order_item("ord_ms_tie", 1, "prod_float", "sel_tie_b", "2018-03-18 10:00:00", "100.00", "10.00")
    fb.add_order_item("ord_ms_tie", 2, "prod_float", "sel_tie_a", "2018-03-18 10:00:00", "50.00", "5.00")
    fb.add_order_item("ord_ms_tie", 3, "prod_float", "sel_tie_a", "2018-03-18 10:00:00", "50.00", "5.00")

    # 5b. Multi-item SUM(price) beats single high-price item: sel_tie_z (60+50=110) > sel_tie_a (100)
    fb.add_order(
        "ord_ms_sum_wins",
        "cust_zip_lead0",
        "delivered",
        "2018-03-17 09:00:00",
        "2018-03-17 10:00:00",
        "2018-03-18 10:00:00",
        "2018-03-22 10:00:00",
        "2018-03-21 00:00:00",
    )
    fb.add_order_item("ord_ms_sum_wins", 1, "prod_float", "sel_tie_a", "2018-03-19 10:00:00", "100.00", "10.00")
    fb.add_order_item("ord_ms_sum_wins", 2, "prod_float", "sel_tie_z", "2018-03-19 10:00:00", "60.00", "8.00")
    fb.add_order_item("ord_ms_sum_wins", 3, "prod_float", "sel_tie_z", "2018-03-19 10:00:00", "50.00", "8.00")

    # 5c. Local primary (SP) + remote secondary (RJ) -> is_interstate=TRUE, MULTI->SP
    fb.add_order(
        "ord_ms_local_primary_remote_sec",
        "cust_zip_lead0",
        "delivered",
        "2018-03-18 09:00:00",
        "2018-03-18 10:00:00",
        "2018-03-19 10:00:00",
        "2018-03-22 10:00:00",
        "2018-03-25 00:00:00",
    )
    fb.add_order_item("ord_ms_local_primary_remote_sec", 1, "prod_float", "sel_tie_a", "2018-03-20 10:00:00", "100.00", "10.00")
    fb.add_order_item("ord_ms_local_primary_remote_sec", 2, "prod_float", "sel_rj_1", "2018-03-20 10:00:00", "20.00", "12.00")

    # 5d. Multi-seller same remote state (2 sellers in RJ -> SP customer): RJ->SP
    fb.add_order(
        "ord_ms_same_remote_state",
        "cust_zip_lead0",
        "delivered",
        "2018-03-19 09:00:00",
        "2018-03-19 10:00:00",
        "2018-03-20 10:00:00",
        "2018-03-24 10:00:00",
        "2018-03-26 00:00:00",
    )
    fb.add_order_item("ord_ms_same_remote_state", 1, "prod_float", "sel_rj_1", "2018-03-21 10:00:00", "60.00", "10.00")
    fb.add_order_item("ord_ms_same_remote_state", 2, "prod_float", "sel_rj_2", "2018-03-21 10:00:00", "40.00", "10.00")

    # 5e. Multi-seller same local state (2 sellers in SP -> SP customer): is_interstate=FALSE, SP->SP
    fb.add_order(
        "ord_ms_same_local_state",
        "cust_zip_lead0",
        "delivered",
        "2018-03-20 09:00:00",
        "2018-03-20 10:00:00",
        "2018-03-21 10:00:00",
        "2018-03-23 10:00:00",
        "2018-03-25 00:00:00",
    )
    fb.add_order_item("ord_ms_same_local_state", 1, "prod_float", "sel_tie_a", "2018-03-22 10:00:00", "70.00", "8.00")
    fb.add_order_item("ord_ms_same_local_state", 2, "prod_float", "sel_sp_2", "2018-03-22 10:00:00", "30.00", "7.00")

    # 5f. Multi-seller DF destination with zero-price + MULTI->DF
    fb.add_order(
        "ord_ms_multi_df_zero_price",
        "cust_df",
        "delivered",
        "2018-03-21 09:00:00",
        "2018-03-21 10:00:00",
        "2018-03-22 10:00:00",
        "2018-03-25 10:00:00",
        "2018-03-25 00:00:00",
    )
    fb.add_order_item("ord_ms_multi_df_zero_price", 1, "prod_float", "sel_tie_a", "2018-03-23 10:00:00", "0.00", "6.50")
    fb.add_order_item("ord_ms_multi_df_zero_price", 2, "prod_float", "sel_tie_z", "2018-03-23 10:00:00", "0.00", "6.00")

    # --- 6) Identical order_approved_at timestamp tie for deterministic modeling view ordering ---
    fb.add_order(
        "ord_tie_ts_b",
        "cust_zip_lead0",
        "delivered",
        "2018-04-01 11:00:00",
        "2018-04-01 12:00:00",
        "2018-04-02 10:00:00",
        "2018-04-05 10:00:00",
        "2018-04-10 00:00:00",
    )
    fb.add_order_item("ord_tie_ts_b", 1, "prod_float", "sel_shared_loc", "2018-04-03 12:00:00", "42.00", "8.00")

    fb.add_order(
        "ord_tie_ts_a",
        "cust_zip_lead0",
        "delivered",
        "2018-04-01 11:30:00",
        "2018-04-01 12:00:00",
        "2018-04-02 10:00:00",
        "2018-04-05 10:00:00",
        "2018-04-10 00:00:00",
    )
    fb.add_order_item("ord_tie_ts_a", 1, "prod_float", "sel_shared_loc", "2018-04-03 12:00:00", "42.00", "8.00")

    return fb


def build_workload_fixture() -> OlistFixtureBuilder:
    """Realistic multi-month (2017-01 to 2018-08) 5-region workload fixture for Tier 4."""
    fb = OlistFixtureBuilder(bom_files={"product_category_name_translation.csv"})

    translations = [
        ("cama_mesa_banho", "bed_bath_table"),
        ("beleza_saude", "health_beauty"),
        ("esporte_lazer", "sports_leisure"),
        ("informatica_acessorios", "computers_accessories"),
        ("moveis_decoracao", "furniture_decor"),
    ]
    for pt_cat, en_cat in translations:
        fb.add_category_translation(pt_cat, en_cat)

    fb.add_product("prod_w1", "cama_mesa_banho", "32.0", "240.0", "2.0", "600.0", "25.0", "10.0", "15.0")
    fb.add_product("prod_w2", "beleza_saude", "28.0", "180.0", "1.0", "250.0", "15.0", "8.0", "8.0")
    fb.add_product("prod_w3", "esporte_lazer", "45.0", "400.0", "3.0", "1500.0", "40.0", "20.0", "15.0")
    fb.add_product("prod_w4", "informatica_acessorios", "38.0", "310.0", "2.0", "450.0", "20.0", "5.0", "15.0")
    fb.add_product("prod_w5", "pc_gamer", "30.0", "150.0", "1.0", "800.0", "20.0", "15.0", "10.0")  # untranslated

    # Sellers across all 5 regions
    sellers_spec = [
        ("sel_w_sp1", "01001", "sao paulo", "SP"),      # SE
        ("sel_w_rj1", "20040", "rio de janeiro", "RJ"), # SE
        ("sel_w_pr1", "80010", "curitiba", "PR"),       # S
        ("sel_w_ba1", "40010", "salvador", "BA"),       # NE
        ("sel_w_go1", "74000", "goiania", "GO"),        # CO
        ("sel_w_am1", "69005", "manaus", "AM"),         # N
    ]
    for sid, zp, city, st in sellers_spec:
        fb.add_seller(sid, zp, city, st)

    # Customers across all 5 regions
    customers_spec = [
        ("cust_w_se_sp", "01001", "sao paulo", "SP"),
        ("cust_w_se_mg", "30110", "belo horizonte", "MG"),
        ("cust_w_s_rs", "90010", "porto alegre", "RS"),
        ("cust_w_ne_pe", "50010", "recife", "PE"),
        ("cust_w_co_df", "70040", "brasilia", "DF"),
        ("cust_w_n_pa", "66010", "belem", "PA"),
    ]
    for cid, zp, city, st in customers_spec:
        fb.add_customer(cid, f"uniq_{cid}", zp, city, st)

    # Multi-month cohort from 2017-01 through 2018-08 (8 cohorts x 4 evaluable orders = 32 evaluable)
    months = [
        (2017, 1),
        (2017, 4),
        (2017, 7),
        (2017, 10),
        (2018, 1),
        (2018, 4),
        (2018, 6),
        (2018, 8),
    ]
    prod_ids = ["prod_w1", "prod_w2", "prod_w3", "prod_w4", "prod_w5"]
    seller_ids = [s[0] for s in sellers_spec]
    cust_ids = [c[0] for c in customers_spec]

    seq = 0
    for m_idx, (yr, mo) in enumerate(months):
        for k in range(4):
            seq += 1
            oid = f"ord_w_{yr}_{mo:02d}_{k + 1}"
            cid = cust_ids[(m_idx + k) % len(cust_ids)]
            sid = seller_ids[(m_idx + k * 2) % len(seller_ids)]
            pid = prod_ids[(m_idx + k) % len(prod_ids)]

            day = 2 + k * 4
            purchase_ts = f"{yr}-{mo:02d}-{day:02d} 09:00:00"
            approved_ts = f"{yr}-{mo:02d}-{day:02d} 11:00:00"
            carrier_ts = (
                f"{yr}-{mo:02d}-{day + 1:02d} 10:00:00"
                if seq % 7 != 0
                else f"{yr}-{mo:02d}-{day:02d} 09:30:00"  # periodic carrier anomaly
            )
            est_day = day + 7
            # Make ~1/3 late (+2 days), rest on time (-2 or 0 days)
            if seq % 3 == 0:
                deliv_ts = f"{yr}-{mo:02d}-{est_day + 2:02d} 14:00:00"
            elif seq % 3 == 1:
                deliv_ts = f"{yr}-{mo:02d}-{est_day:02d} 18:00:00"
            else:
                deliv_ts = f"{yr}-{mo:02d}-{est_day - 2:02d} 12:00:00"
            est_ts = f"{yr}-{mo:02d}-{est_day:02d} 00:00:00"

            fb.add_order(oid, cid, "delivered", purchase_ts, approved_ts, carrier_ts, deliv_ts, est_ts)
            fb.add_order_item(
                oid,
                1,
                pid,
                sid,
                f"{yr}-{mo:02d}-{day + 2:02d} 11:00:00",
                f"{80 + seq * 5:.2f}",
                f"{12 + (seq % 4) * 3:.2f}",
            )
            # Multi-seller basket every 5th order
            if seq % 5 == 0:
                sid2 = seller_ids[(m_idx + k * 2 + 1) % len(seller_ids)]
                fb.add_order_item(
                    oid,
                    2,
                    prod_ids[(m_idx + k + 1) % len(prod_ids)],
                    sid2,
                    f"{yr}-{mo:02d}-{day + 2:02d} 11:00:00",
                    "35.00",
                    "9.00",
                )

    # Identical approved_at tie pair in 2018-05 for deterministic ordering check
    fb.add_order(
        "ord_w_tie_02",
        "cust_w_se_sp",
        "delivered",
        "2018-05-10 10:00:00",
        "2018-05-10 12:00:00",
        "2018-05-11 10:00:00",
        "2018-05-15 10:00:00",
        "2018-05-20 00:00:00",
    )
    fb.add_order_item("ord_w_tie_02", 1, "prod_w1", "sel_w_sp1", "2018-05-12 12:00:00", "90.00", "10.00")

    fb.add_order(
        "ord_w_tie_01",
        "cust_w_se_sp",
        "delivered",
        "2018-05-10 11:00:00",
        "2018-05-10 12:00:00",
        "2018-05-11 10:00:00",
        "2018-05-16 10:00:00",
        "2018-05-20 00:00:00",
    )
    fb.add_order_item("ord_w_tie_01", 1, "prod_w2", "sel_w_rj1", "2018-05-12 12:00:00", "90.00", "10.00")

    # Non-evaluable audit cohort (UNAPPROVED, no_items, not_delivered_status, missing_delivery_date, seq violation)
    fb.add_order(
        "ord_w_unapproved",
        "cust_w_se_sp",
        "canceled",
        "2017-04-15 10:00:00",
        "",
        "",
        "",
        "2017-04-28 00:00:00",
    )
    fb.add_order(
        "ord_w_no_items",
        "cust_w_ne_pe",
        "delivered",
        "2017-07-20 10:00:00",
        "2017-07-20 11:00:00",
        "2017-07-21 10:00:00",
        "2017-07-25 10:00:00",
        "2017-07-30 00:00:00",
    )
    fb.add_order(
        "ord_w_shipped",
        "cust_w_s_rs",
        "shipped",
        "2018-01-20 10:00:00",
        "2018-01-20 11:00:00",
        "2018-01-21 10:00:00",
        "",
        "2018-01-30 00:00:00",
    )
    fb.add_order_item("ord_w_shipped", 1, "prod_w3", "sel_w_pr1", "2018-01-22 11:00:00", "110.00", "14.00")

    fb.add_order(
        "ord_w_missing_deliv",
        "cust_w_co_df",
        "delivered",
        "2018-04-20 10:00:00",
        "2018-04-20 11:00:00",
        "2018-04-21 10:00:00",
        "",
        "2018-04-30 00:00:00",
    )
    fb.add_order_item("ord_w_missing_deliv", 1, "prod_w4", "sel_w_go1", "2018-04-22 11:00:00", "75.00", "11.00")

    fb.add_order(
        "ord_w_seq_bad",
        "cust_w_n_pa",
        "delivered",
        "2018-08-20 10:00:00",
        "2018-08-20 11:00:00",
        "2018-08-21 10:00:00",
        "2018-08-20 09:00:00",  # delivered < approved
        "2018-08-30 00:00:00",
    )
    fb.add_order_item("ord_w_seq_bad", 1, "prod_w1", "sel_w_am1", "2018-08-22 11:00:00", "95.00", "16.00")

    return fb
