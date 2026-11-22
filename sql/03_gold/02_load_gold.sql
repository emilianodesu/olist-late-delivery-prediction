-- Milestone M4: Idempotent Gold Layer Dimensional & Fact Load
-- Executes atomically inside BEGIN ... COMMIT.
-- Pure PostgreSQL SQL (no psql metacommands) for psycopg compatibility.

BEGIN;

TRUNCATE TABLE
    gold.fact_order_delivery,
    gold.fact_order_items,
    gold.dim_location,
    gold.dim_seller,
    gold.dim_product,
    gold.dim_date
RESTART IDENTITY CASCADE;

-- 1. Date Dimension (dynamic MIN..MAX across all 5 silver.orders timestamp columns; ISO-8601 ISODOW)
WITH date_bounds AS (
    SELECT
        LEAST(
            MIN(order_purchase_timestamp::date),
            MIN(order_approved_at::date),
            MIN(order_delivered_carrier_date::date),
            MIN(order_delivered_customer_date::date),
            MIN(order_estimated_delivery_date::date)
        ) AS min_date,
        GREATEST(
            MAX(order_purchase_timestamp::date),
            MAX(order_approved_at::date),
            MAX(order_delivered_carrier_date::date),
            MAX(order_delivered_customer_date::date),
            MAX(order_estimated_delivery_date::date)
        ) AS max_date
    FROM silver.orders
)
INSERT INTO gold.dim_date (
    date_key,
    full_date,
    year,
    quarter,
    month,
    day,
    day_of_week,
    is_weekend,
    year_month
)
SELECT
    TO_CHAR(gs::date, 'YYYYMMDD')::INTEGER AS date_key,
    gs::date AS full_date,
    EXTRACT(YEAR FROM gs::date)::INTEGER AS year,
    EXTRACT(QUARTER FROM gs::date)::INTEGER AS quarter,
    EXTRACT(MONTH FROM gs::date)::INTEGER AS month,
    EXTRACT(DAY FROM gs::date)::INTEGER AS day,
    EXTRACT(ISODOW FROM gs::date)::INTEGER AS day_of_week,
    (EXTRACT(ISODOW FROM gs::date)::INTEGER IN (6, 7)) AS is_weekend,
    TO_CHAR(gs::date, 'YYYY-MM') AS year_month
FROM date_bounds AS db
CROSS JOIN LATERAL generate_series(
    db.min_date::timestamp,
    db.max_date::timestamp,
    INTERVAL '1 day'
) AS gs
WHERE db.min_date IS NOT NULL
  AND db.max_date IS NOT NULL
ORDER BY gs::date ASC;

-- 2. Product Dimension
INSERT INTO gold.dim_product (
    product_id,
    category_name_pt,
    category_name_en,
    weight_g,
    length_cm,
    height_cm,
    width_cm,
    volume_cm3,
    photos_qty
)
SELECT
    product_id,
    product_category_name AS category_name_pt,
    category_name_en,
    product_weight_g AS weight_g,
    product_length_cm AS length_cm,
    product_height_cm AS height_cm,
    product_width_cm AS width_cm,
    (product_length_cm * product_height_cm * product_width_cm)::NUMERIC(22, 6) AS volume_cm3,
    product_photos_qty AS photos_qty
FROM silver.products
ORDER BY product_id ASC;

-- 3. Seller Dimension
INSERT INTO gold.dim_seller (
    seller_id,
    seller_zip_code_prefix,
    seller_city,
    seller_state
)
SELECT
    seller_id,
    seller_zip_code_prefix,
    seller_city,
    seller_state
FROM silver.sellers
ORDER BY seller_id ASC;

-- 4. Location Dimension (deduplicated customer + seller locations mapped to 27 IBGE UFs -> 5 regions)
WITH distinct_locations AS (
    SELECT
        COALESCE(customer_zip_code_prefix, '00000') AS zip_code_prefix,
        COALESCE(customer_city, 'unknown') AS city,
        customer_state AS state
    FROM silver.customers
    WHERE customer_state IS NOT NULL

    UNION

    SELECT
        COALESCE(seller_zip_code_prefix, '00000') AS zip_code_prefix,
        COALESCE(seller_city, 'unknown') AS city,
        seller_state AS state
    FROM silver.sellers
    WHERE seller_state IS NOT NULL
)
INSERT INTO gold.dim_location (
    zip_code_prefix,
    city,
    state,
    region
)
SELECT
    dl.zip_code_prefix,
    dl.city,
    dl.state,
    CASE dl.state
        -- Norte (7)
        WHEN 'AC' THEN 'N'
        WHEN 'AP' THEN 'N'
        WHEN 'AM' THEN 'N'
        WHEN 'PA' THEN 'N'
        WHEN 'RO' THEN 'N'
        WHEN 'RR' THEN 'N'
        WHEN 'TO' THEN 'N'
        -- Nordeste (9)
        WHEN 'AL' THEN 'NE'
        WHEN 'BA' THEN 'NE'
        WHEN 'CE' THEN 'NE'
        WHEN 'MA' THEN 'NE'
        WHEN 'PB' THEN 'NE'
        WHEN 'PE' THEN 'NE'
        WHEN 'PI' THEN 'NE'
        WHEN 'RN' THEN 'NE'
        WHEN 'SE' THEN 'NE'
        -- Centro-Oeste (4)
        WHEN 'DF' THEN 'CO'
        WHEN 'GO' THEN 'CO'
        WHEN 'MT' THEN 'CO'
        WHEN 'MS' THEN 'CO'
        -- Sudeste (4)
        WHEN 'ES' THEN 'SE'
        WHEN 'MG' THEN 'SE'
        WHEN 'RJ' THEN 'SE'
        WHEN 'SP' THEN 'SE'
        -- Sul (3)
        WHEN 'PR' THEN 'S'
        WHEN 'RS' THEN 'S'
        WHEN 'SC' THEN 'S'
        ELSE NULL
    END AS region
FROM distinct_locations AS dl
ORDER BY dl.state ASC, dl.city ASC, dl.zip_code_prefix ASC;

-- 5. Order Items Fact (100% of silver.order_items)
INSERT INTO gold.fact_order_items (
    order_id,
    order_item_id,
    purchase_date_key,
    approved_date_key,
    product_key,
    seller_key,
    customer_location_key,
    seller_location_key,
    shipping_limit_date,
    price,
    freight_value,
    item_total_value
)
SELECT
    oi.order_id,
    oi.order_item_id,
    dd_purch.date_key AS purchase_date_key,
    dd_app.date_key AS approved_date_key,
    dp.product_key,
    ds.seller_key,
    dl_cust.location_key AS customer_location_key,
    dl_sel.location_key AS seller_location_key,
    oi.shipping_limit_date,
    oi.price,
    oi.freight_value,
    (oi.price + oi.freight_value)::NUMERIC(12, 2) AS item_total_value
FROM silver.order_items AS oi
INNER JOIN silver.orders AS o
    ON o.order_id = oi.order_id
INNER JOIN silver.customers AS c
    ON c.customer_id = o.customer_id
INNER JOIN silver.sellers AS s
    ON s.seller_id = oi.seller_id
INNER JOIN gold.dim_product AS dp
    ON dp.product_id = oi.product_id
INNER JOIN gold.dim_seller AS ds
    ON ds.seller_id = oi.seller_id
LEFT JOIN gold.dim_date AS dd_purch
    ON dd_purch.full_date = o.order_purchase_timestamp::date
LEFT JOIN gold.dim_date AS dd_app
    ON dd_app.full_date = o.order_approved_at::date
LEFT JOIN gold.dim_location AS dl_cust
    ON dl_cust.zip_code_prefix = COALESCE(c.customer_zip_code_prefix, '00000')
   AND dl_cust.city = COALESCE(c.customer_city, 'unknown')
   AND dl_cust.state = c.customer_state
LEFT JOIN gold.dim_location AS dl_sel
    ON dl_sel.zip_code_prefix = COALESCE(s.seller_zip_code_prefix, '00000')
   AND dl_sel.city = COALESCE(s.seller_city, 'unknown')
   AND dl_sel.state = s.seller_state
ORDER BY oi.order_id ASC, oi.order_item_id ASC;

-- 6. Order Delivery Fact (100% of silver.orders; pre-aggregated items + deterministic multi-seller resolution)
WITH order_item_agg AS (
    SELECT
        oi.order_id,
        COUNT(*)::INTEGER AS item_count,
        COUNT(DISTINCT oi.product_id)::INTEGER AS distinct_product_count,
        COUNT(DISTINCT oi.seller_id)::INTEGER AS seller_count,
        (COUNT(DISTINCT oi.seller_id) > 1) AS is_multi_seller,
        COUNT(DISTINCT s.seller_state)::INTEGER AS distinct_seller_state_count,
        COALESCE(BOOL_OR(s.seller_state <> c.customer_state), FALSE) AS is_interstate,
        COALESCE(SUM(oi.price), 0.00)::NUMERIC(12, 2) AS total_price,
        COALESCE(SUM(oi.freight_value), 0.00)::NUMERIC(12, 2) AS total_freight,
        COALESCE(SUM(oi.price + oi.freight_value), 0.00)::NUMERIC(12, 2) AS total_order_value,
        COALESCE(SUM(COALESCE(dp.weight_g, 0.00)), 0.00)::NUMERIC(14, 2) AS total_weight_g,
        COALESCE(MAX(COALESCE(dp.weight_g, 0.00)), 0.00)::NUMERIC(12, 2) AS max_item_weight_g,
        COALESCE(SUM(COALESCE(dp.volume_cm3, 0.000000)), 0.000000)::NUMERIC(24, 6) AS total_volume_cm3
    FROM silver.order_items AS oi
    INNER JOIN silver.orders AS o
        ON o.order_id = oi.order_id
    INNER JOIN silver.customers AS c
        ON c.customer_id = o.customer_id
    INNER JOIN silver.sellers AS s
        ON s.seller_id = oi.seller_id
    INNER JOIN gold.dim_product AS dp
        ON dp.product_id = oi.product_id
    GROUP BY oi.order_id
),
seller_order_totals AS (
    SELECT
        oi.order_id,
        oi.seller_id,
        SUM(oi.price) AS seller_price_sum
    FROM silver.order_items AS oi
    GROUP BY oi.order_id, oi.seller_id
),
primary_seller AS (
    SELECT
        ranked.order_id,
        ranked.seller_id AS primary_seller_id,
        s.seller_state AS primary_seller_state,
        s.seller_zip_code_prefix AS primary_seller_zip_code_prefix,
        s.seller_city AS primary_seller_city
    FROM (
        SELECT
            order_id,
            seller_id,
            ROW_NUMBER() OVER (
                PARTITION BY order_id
                ORDER BY seller_price_sum DESC, seller_id ASC
            ) AS rn
        FROM seller_order_totals
    ) AS ranked
    INNER JOIN silver.sellers AS s
        ON s.seller_id = ranked.seller_id
    WHERE ranked.rn = 1
),
category_order_totals AS (
    SELECT
        oi.order_id,
        dp.category_name_en,
        SUM(oi.price) AS category_price_sum
    FROM silver.order_items AS oi
    INNER JOIN gold.dim_product AS dp
        ON dp.product_id = oi.product_id
    GROUP BY oi.order_id, dp.category_name_en
),
primary_category AS (
    SELECT
        ranked.order_id,
        ranked.category_name_en AS primary_category_en
    FROM (
        SELECT
            order_id,
            category_name_en,
            ROW_NUMBER() OVER (
                PARTITION BY order_id
                ORDER BY category_price_sum DESC, category_name_en ASC
            ) AS rn
        FROM category_order_totals
    ) AS ranked
    WHERE ranked.rn = 1
)
INSERT INTO gold.fact_order_delivery (
    order_id,
    customer_id,
    purchase_date_key,
    approved_date_key,
    estimated_date_key,
    delivered_date_key,
    customer_location_key,
    primary_seller_key,
    primary_seller_location_key,
    order_purchase_timestamp,
    order_approved_at,
    order_estimated_delivery_date,
    order_delivered_carrier_date,
    order_delivered_customer_date,
    promised_days_from_approval,
    approval_delay_hours,
    item_count,
    distinct_product_count,
    seller_count,
    is_multi_seller,
    total_price,
    total_freight,
    total_order_value,
    freight_ratio,
    total_weight_g,
    max_item_weight_g,
    total_volume_cm3,
    primary_category_en,
    customer_state,
    customer_region,
    primary_seller_id,
    primary_seller_state,
    distinct_seller_state_count,
    is_interstate,
    route_state_pair,
    order_status,
    is_evaluable,
    exclusion_reason,
    has_carrier_date_anomaly,
    is_late,
    delay_days
)
SELECT
    o.order_id,
    o.customer_id,
    dd_purch.date_key AS purchase_date_key,
    dd_app.date_key AS approved_date_key,
    dd_est.date_key AS estimated_date_key,
    dd_deliv.date_key AS delivered_date_key,
    dl_cust.location_key AS customer_location_key,
    ds_prim.seller_key AS primary_seller_key,
    dl_prim_sel.location_key AS primary_seller_location_key,
    o.order_purchase_timestamp,
    o.order_approved_at,
    o.order_estimated_delivery_date,
    o.order_delivered_carrier_date,
    o.order_delivered_customer_date,
    CASE
        WHEN o.order_estimated_delivery_date IS NOT NULL
         AND o.order_approved_at IS NOT NULL
            THEN (o.order_estimated_delivery_date::date - o.order_approved_at::date)
        ELSE NULL
    END AS promised_days_from_approval,
    CASE
        WHEN o.order_approved_at IS NOT NULL
         AND o.order_purchase_timestamp IS NOT NULL
            THEN ROUND(
                (EXTRACT(EPOCH FROM (o.order_approved_at - o.order_purchase_timestamp)) / 3600.0)::NUMERIC,
                2
            )::NUMERIC(10, 2)
        ELSE NULL
    END AS approval_delay_hours,
    COALESCE(agg.item_count, 0) AS item_count,
    COALESCE(agg.distinct_product_count, 0) AS distinct_product_count,
    COALESCE(agg.seller_count, 0) AS seller_count,
    COALESCE(agg.is_multi_seller, FALSE) AS is_multi_seller,
    COALESCE(agg.total_price, 0.00)::NUMERIC(12, 2) AS total_price,
    COALESCE(agg.total_freight, 0.00)::NUMERIC(12, 2) AS total_freight,
    COALESCE(agg.total_order_value, 0.00)::NUMERIC(12, 2) AS total_order_value,
    CASE
        WHEN COALESCE(agg.total_price, 0.00) > 0
            THEN ROUND((COALESCE(agg.total_freight, 0.00) / agg.total_price)::NUMERIC, 6)::NUMERIC(14, 6)
        ELSE 0.000000::NUMERIC(14, 6)
    END AS freight_ratio,
    COALESCE(agg.total_weight_g, 0.00)::NUMERIC(14, 2) AS total_weight_g,
    COALESCE(agg.max_item_weight_g, 0.00)::NUMERIC(12, 2) AS max_item_weight_g,
    COALESCE(agg.total_volume_cm3, 0.000000)::NUMERIC(24, 6) AS total_volume_cm3,
    COALESCE(pc.primary_category_en, 'unknown') AS primary_category_en,
    c.customer_state,
    dl_cust.region AS customer_region,
    ps.primary_seller_id,
    ps.primary_seller_state,
    COALESCE(agg.distinct_seller_state_count, 0) AS distinct_seller_state_count,
    COALESCE(agg.is_interstate, FALSE) AS is_interstate,
    CASE
        WHEN COALESCE(agg.distinct_seller_state_count, 0) > 1
            THEN 'MULTI->' || c.customer_state
        WHEN COALESCE(agg.distinct_seller_state_count, 0) = 1
            THEN ps.primary_seller_state || '->' || c.customer_state
        ELSE NULL
    END AS route_state_pair,
    o.order_status,
    oa.is_evaluable,
    oa.exclusion_reason,
    oa.has_carrier_date_anomaly,
    CASE
        WHEN oa.is_evaluable
            THEN (o.order_delivered_customer_date::date > o.order_estimated_delivery_date::date)::INTEGER
        ELSE NULL
    END AS is_late,
    CASE
        WHEN oa.is_evaluable
            THEN (o.order_delivered_customer_date::date - o.order_estimated_delivery_date::date)
        ELSE NULL
    END AS delay_days
FROM silver.orders AS o
INNER JOIN silver.order_audit AS oa
    ON oa.order_id = o.order_id
INNER JOIN silver.customers AS c
    ON c.customer_id = o.customer_id
LEFT JOIN order_item_agg AS agg
    ON agg.order_id = o.order_id
LEFT JOIN primary_seller AS ps
    ON ps.order_id = o.order_id
LEFT JOIN primary_category AS pc
    ON pc.order_id = o.order_id
LEFT JOIN gold.dim_date AS dd_purch
    ON dd_purch.full_date = o.order_purchase_timestamp::date
LEFT JOIN gold.dim_date AS dd_app
    ON dd_app.full_date = o.order_approved_at::date
LEFT JOIN gold.dim_date AS dd_est
    ON dd_est.full_date = o.order_estimated_delivery_date::date
LEFT JOIN gold.dim_date AS dd_deliv
    ON dd_deliv.full_date = o.order_delivered_customer_date::date
LEFT JOIN gold.dim_location AS dl_cust
    ON dl_cust.zip_code_prefix = COALESCE(c.customer_zip_code_prefix, '00000')
   AND dl_cust.city = COALESCE(c.customer_city, 'unknown')
   AND dl_cust.state = c.customer_state
LEFT JOIN gold.dim_seller AS ds_prim
    ON ds_prim.seller_id = ps.primary_seller_id
LEFT JOIN gold.dim_location AS dl_prim_sel
    ON dl_prim_sel.zip_code_prefix = COALESCE(ps.primary_seller_zip_code_prefix, '00000')
   AND dl_prim_sel.city = COALESCE(ps.primary_seller_city, 'unknown')
   AND dl_prim_sel.state = ps.primary_seller_state
ORDER BY o.order_id ASC;

COMMIT;
