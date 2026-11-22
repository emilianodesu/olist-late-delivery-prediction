-- Milestone M3: Idempotent Silver Layer Cleaning, Normalization & Exclusion Audit
-- Executes atomically inside BEGIN ... COMMIT.
-- Pure PostgreSQL SQL (no psql metacommands) for psycopg compatibility.

BEGIN;

TRUNCATE TABLE
    silver.order_audit,
    silver.order_items,
    silver.orders,
    silver.products,
    silver.sellers,
    silver.customers
CASCADE;

-- 1. Customers
INSERT INTO silver.customers (
    customer_id,
    customer_unique_id,
    customer_zip_code_prefix,
    customer_city,
    customer_state
)
SELECT
    TRIM(customer_id) AS customer_id,
    NULLIF(TRIM(customer_unique_id), '') AS customer_unique_id,
    CASE
        WHEN NULLIF(TRIM(customer_zip_code_prefix), '') IS NULL THEN NULL
        WHEN char_length(TRIM(customer_zip_code_prefix)) <= 5 THEN LPAD(TRIM(customer_zip_code_prefix), 5, '0')
        ELSE TRIM(customer_zip_code_prefix)
    END AS customer_zip_code_prefix,
    NULLIF(LOWER(TRIM(REGEXP_REPLACE(customer_city, '\s+', ' ', 'g'))), '') AS customer_city,
    NULLIF(UPPER(TRIM(customer_state)), '') AS customer_state
FROM bronze.customers;

-- 2. Sellers
INSERT INTO silver.sellers (
    seller_id,
    seller_zip_code_prefix,
    seller_city,
    seller_state
)
SELECT
    TRIM(seller_id) AS seller_id,
    CASE
        WHEN NULLIF(TRIM(seller_zip_code_prefix), '') IS NULL THEN NULL
        WHEN char_length(TRIM(seller_zip_code_prefix)) <= 5 THEN LPAD(TRIM(seller_zip_code_prefix), 5, '0')
        ELSE TRIM(seller_zip_code_prefix)
    END AS seller_zip_code_prefix,
    NULLIF(LOWER(TRIM(REGEXP_REPLACE(seller_city, '\s+', ' ', 'g'))), '') AS seller_city,
    NULLIF(UPPER(TRIM(seller_state)), '') AS seller_state
FROM bronze.sellers;

-- 3. Products (deduplicated category_translation LEFT JOIN + 'unknown' fallback)
WITH category_map AS (
    SELECT DISTINCT ON (LOWER(TRIM(product_category_name)))
        LOWER(TRIM(product_category_name)) AS category_name_pt,
        NULLIF(LOWER(TRIM(product_category_name_english)), '') AS category_name_en
    FROM bronze.category_translation
    WHERE NULLIF(TRIM(product_category_name), '') IS NOT NULL
    ORDER BY
        LOWER(TRIM(product_category_name)),
        (NULLIF(TRIM(product_category_name_english), '') IS NULL),
        product_category_name_english
)
INSERT INTO silver.products (
    product_id,
    product_category_name,
    category_name_en,
    product_name_length,
    product_description_length,
    product_photos_qty,
    product_weight_g,
    product_length_cm,
    product_height_cm,
    product_width_cm
)
SELECT
    TRIM(p.product_id) AS product_id,
    NULLIF(LOWER(TRIM(p.product_category_name)), '') AS product_category_name,
    COALESCE(NULLIF(LOWER(TRIM(t.category_name_en)), ''), 'unknown') AS category_name_en,
    NULLIF(TRIM(p.product_name_lenght), '')::NUMERIC::INTEGER AS product_name_length,
    NULLIF(TRIM(p.product_description_lenght), '')::NUMERIC::INTEGER AS product_description_length,
    NULLIF(TRIM(p.product_photos_qty), '')::NUMERIC::INTEGER AS product_photos_qty,
    NULLIF(TRIM(p.product_weight_g), '')::NUMERIC(10, 2) AS product_weight_g,
    NULLIF(TRIM(p.product_length_cm), '')::NUMERIC(10, 2) AS product_length_cm,
    NULLIF(TRIM(p.product_height_cm), '')::NUMERIC(10, 2) AS product_height_cm,
    NULLIF(TRIM(p.product_width_cm), '')::NUMERIC(10, 2) AS product_width_cm
FROM bronze.products AS p
LEFT JOIN category_map AS t
    ON NULLIF(LOWER(TRIM(p.product_category_name)), '') = t.category_name_pt;

-- 4. Orders
INSERT INTO silver.orders (
    order_id,
    customer_id,
    order_status,
    order_purchase_timestamp,
    order_approved_at,
    order_delivered_carrier_date,
    order_delivered_customer_date,
    order_estimated_delivery_date
)
SELECT
    TRIM(order_id) AS order_id,
    TRIM(customer_id) AS customer_id,
    LOWER(TRIM(order_status)) AS order_status,
    NULLIF(TRIM(order_purchase_timestamp), '')::TIMESTAMP AS order_purchase_timestamp,
    NULLIF(TRIM(order_approved_at), '')::TIMESTAMP AS order_approved_at,
    NULLIF(TRIM(order_delivered_carrier_date), '')::TIMESTAMP AS order_delivered_carrier_date,
    NULLIF(TRIM(order_delivered_customer_date), '')::TIMESTAMP AS order_delivered_customer_date,
    NULLIF(TRIM(order_estimated_delivery_date), '')::TIMESTAMP AS order_estimated_delivery_date
FROM bronze.orders;

-- 5. Order Items
INSERT INTO silver.order_items (
    order_id,
    order_item_id,
    product_id,
    seller_id,
    shipping_limit_date,
    price,
    freight_value
)
SELECT
    TRIM(order_id) AS order_id,
    NULLIF(TRIM(order_item_id), '')::NUMERIC::INTEGER AS order_item_id,
    TRIM(product_id) AS product_id,
    TRIM(seller_id) AS seller_id,
    NULLIF(TRIM(shipping_limit_date), '')::TIMESTAMP AS shipping_limit_date,
    NULLIF(TRIM(price), '')::NUMERIC(10, 2) AS price,
    NULLIF(TRIM(freight_value), '')::NUMERIC(10, 2) AS freight_value
FROM bronze.order_items;

-- 6. Order Audit (100% of silver.orders; NOT NULL-safe boolean flags; 9-level hierarchy)
WITH item_counts AS (
    SELECT
        order_id,
        COUNT(*) AS item_count
    FROM silver.order_items
    GROUP BY order_id
),
flags AS (
    SELECT
        o.order_id,
        (o.order_approved_at IS NOT NULL) AS has_approved_at,
        (COALESCE(ic.item_count, 0) > 0) AS has_items,
        (o.order_status = 'delivered') AS is_delivered_status,
        (o.order_delivered_customer_date IS NOT NULL) AS has_delivery_date,
        (o.order_estimated_delivery_date IS NOT NULL) AS has_estimated_date,
        (
            o.order_approved_at IS NOT NULL
            AND o.order_purchase_timestamp IS NOT NULL
            AND o.order_approved_at < o.order_purchase_timestamp
        ) AS seq_approved_before_purchase,
        (
            o.order_delivered_customer_date IS NOT NULL
            AND o.order_approved_at IS NOT NULL
            AND o.order_delivered_customer_date < o.order_approved_at
        ) AS seq_delivered_before_approved,
        (
            o.order_estimated_delivery_date IS NOT NULL
            AND o.order_approved_at IS NOT NULL
            AND o.order_estimated_delivery_date < o.order_approved_at
        ) AS seq_estimated_before_approved,
        (
            (
                o.order_status = 'delivered'
                AND o.order_delivered_carrier_date IS NULL
            )
            OR (
                o.order_delivered_carrier_date IS NOT NULL
                AND (
                    (o.order_purchase_timestamp IS NOT NULL AND o.order_delivered_carrier_date < o.order_purchase_timestamp)
                    OR (o.order_approved_at IS NOT NULL AND o.order_delivered_carrier_date < o.order_approved_at)
                    OR (o.order_delivered_customer_date IS NOT NULL AND o.order_delivered_customer_date < o.order_delivered_carrier_date)
                )
            )
        ) AS has_carrier_date_anomaly
    FROM silver.orders AS o
    LEFT JOIN item_counts AS ic
        ON ic.order_id = o.order_id
),
classified AS (
    SELECT
        f.*,
        CASE
            WHEN NOT f.has_approved_at THEN 'not_approved'
            WHEN NOT f.has_items THEN 'no_items'
            WHEN NOT f.is_delivered_status THEN 'not_delivered_status'
            WHEN NOT f.has_delivery_date THEN 'missing_delivery_date'
            WHEN NOT f.has_estimated_date THEN 'missing_estimated_date'
            WHEN f.seq_approved_before_purchase THEN 'impossible_seq_approved_before_purchase'
            WHEN f.seq_delivered_before_approved THEN 'impossible_seq_delivered_before_approved'
            WHEN f.seq_estimated_before_approved THEN 'impossible_seq_estimated_before_approved'
            ELSE 'evaluable'
        END AS exclusion_reason
    FROM flags AS f
)
INSERT INTO silver.order_audit (
    order_id,
    has_approved_at,
    has_items,
    is_delivered_status,
    has_delivery_date,
    has_estimated_date,
    seq_approved_before_purchase,
    seq_delivered_before_approved,
    seq_estimated_before_approved,
    has_carrier_date_anomaly,
    is_evaluable,
    exclusion_reason
)
SELECT
    c.order_id,
    c.has_approved_at,
    c.has_items,
    c.is_delivered_status,
    c.has_delivery_date,
    c.has_estimated_date,
    c.seq_approved_before_purchase,
    c.seq_delivered_before_approved,
    c.seq_estimated_before_approved,
    c.has_carrier_date_anomaly,
    (c.exclusion_reason = 'evaluable') AS is_evaluable,
    c.exclusion_reason
FROM classified AS c;

COMMIT;
