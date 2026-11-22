-- Milestone M4: Gold Layer Handoff Views
-- 1. gold.vw_orders_modeling_base (non-leaky approval-time modeling dataset + PIT cutoff date)
-- 2. gold.vw_monthly_delay_audit (monthly exclusion & delay monitoring)
-- 3. gold.vw_layer_reconciliation (Bronze <-> Silver <-> Gold exact count & monetary audit)

CREATE OR REPLACE VIEW gold.vw_orders_modeling_base AS
SELECT
    -- Identifiers
    order_id,
    customer_id,
    -- Approval-time temporal predictors
    order_purchase_timestamp,
    order_approved_at,
    TO_CHAR(order_approved_at, 'YYYY-MM') AS approval_year_month,
    order_estimated_delivery_date,
    promised_days_from_approval,
    approval_delay_hours,
    -- Basket & physical predictors (known at approval)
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
    -- Geography, seller & routing predictors / point-in-time keys
    customer_state,
    customer_region,
    primary_seller_id,
    primary_seller_state,
    distinct_seller_state_count,
    is_interstate,
    route_state_pair,
    -- Point-in-time observability cutoff ONLY (NOT a current-row feature)
    order_delivered_customer_date,
    -- Target variables
    is_late,
    delay_days
FROM gold.fact_order_delivery
WHERE is_evaluable = TRUE
ORDER BY order_approved_at ASC, order_id ASC;

CREATE OR REPLACE VIEW gold.vw_monthly_delay_audit AS
SELECT
    COALESCE(TO_CHAR(order_approved_at, 'YYYY-MM'), 'UNAPPROVED') AS approval_year_month,
    COUNT(*)::BIGINT AS total_orders,
    COUNT(*) FILTER (WHERE order_approved_at IS NOT NULL)::BIGINT AS approved_orders,
    COUNT(*) FILTER (WHERE is_evaluable)::BIGINT AS evaluable_orders,
    COUNT(*) FILTER (WHERE NOT is_evaluable)::BIGINT AS excluded_orders,
    COUNT(*) FILTER (WHERE exclusion_reason = 'not_approved')::BIGINT AS excl_not_approved,
    COUNT(*) FILTER (WHERE exclusion_reason = 'no_items')::BIGINT AS excl_no_items,
    COUNT(*) FILTER (WHERE exclusion_reason = 'not_delivered_status')::BIGINT AS excl_not_delivered_status,
    COUNT(*) FILTER (WHERE exclusion_reason = 'missing_delivery_date')::BIGINT AS excl_missing_delivery_date,
    COUNT(*) FILTER (WHERE exclusion_reason = 'missing_estimated_date')::BIGINT AS excl_missing_estimated_date,
    COUNT(*) FILTER (WHERE exclusion_reason = 'impossible_seq_approved_before_purchase')::BIGINT AS excl_impossible_seq_approved_before_purchase,
    COUNT(*) FILTER (WHERE exclusion_reason = 'impossible_seq_delivered_before_approved')::BIGINT AS excl_impossible_seq_delivered_before_approved,
    COUNT(*) FILTER (WHERE exclusion_reason = 'impossible_seq_estimated_before_approved')::BIGINT AS excl_impossible_seq_estimated_before_approved,
    ROUND(
        COUNT(*) FILTER (WHERE NOT is_evaluable)::NUMERIC / NULLIF(COUNT(*), 0),
        4
    )::NUMERIC(6, 4) AS exclusion_rate,
    ROUND(
        COUNT(*) FILTER (WHERE order_approved_at IS NOT NULL AND NOT is_evaluable)::NUMERIC
        / NULLIF(COUNT(*) FILTER (WHERE order_approved_at IS NOT NULL), 0),
        4
    )::NUMERIC(6, 4) AS approved_exclusion_rate,
    COUNT(*) FILTER (WHERE is_evaluable AND is_late = 1)::BIGINT AS late_orders,
    ROUND(
        COUNT(*) FILTER (WHERE is_evaluable AND is_late = 1)::NUMERIC
        / NULLIF(COUNT(*) FILTER (WHERE is_evaluable), 0),
        4
    )::NUMERIC(6, 4) AS delay_rate,
    COUNT(*) FILTER (WHERE is_evaluable AND has_carrier_date_anomaly)::BIGINT AS carrier_anomaly_orders
FROM gold.fact_order_delivery
GROUP BY COALESCE(TO_CHAR(order_approved_at, 'YYYY-MM'), 'UNAPPROVED')
ORDER BY
    (COALESCE(TO_CHAR(order_approved_at, 'YYYY-MM'), 'UNAPPROVED') = 'UNAPPROVED') ASC,
    approval_year_month ASC;

CREATE OR REPLACE VIEW gold.vw_layer_reconciliation AS
WITH metrics AS (
    SELECT
        'order_count'::TEXT AS metric_name,
        (SELECT COUNT(DISTINCT NULLIF(TRIM(order_id), '')) FROM bronze.orders)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COUNT(DISTINCT order_id) FROM silver.orders)::NUMERIC(14, 2) AS silver_value,
        (SELECT COUNT(DISTINCT order_id) FROM gold.fact_order_delivery)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'order_item_count'::TEXT AS metric_name,
        (SELECT COUNT(*) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COUNT(*) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COUNT(*) FROM gold.fact_order_items)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'total_item_price'::TEXT AS metric_name,
        (SELECT COALESCE(SUM(NULLIF(TRIM(price), '')::NUMERIC(10, 2)), 0) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COALESCE(SUM(price), 0) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COALESCE(SUM(price), 0) FROM gold.fact_order_items)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'total_freight_value'::TEXT AS metric_name,
        (SELECT COALESCE(SUM(NULLIF(TRIM(freight_value), '')::NUMERIC(10, 2)), 0) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COALESCE(SUM(freight_value), 0) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COALESCE(SUM(freight_value), 0) FROM gold.fact_order_items)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'delivery_item_count'::TEXT AS metric_name,
        (SELECT COUNT(*) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COUNT(*) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COALESCE(SUM(item_count), 0) FROM gold.fact_order_delivery)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'delivery_total_price'::TEXT AS metric_name,
        (SELECT COALESCE(SUM(NULLIF(TRIM(price), '')::NUMERIC(10, 2)), 0) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COALESCE(SUM(price), 0) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COALESCE(SUM(total_price), 0) FROM gold.fact_order_delivery)::NUMERIC(14, 2) AS gold_value
    UNION ALL
    SELECT
        'delivery_total_freight'::TEXT AS metric_name,
        (SELECT COALESCE(SUM(NULLIF(TRIM(freight_value), '')::NUMERIC(10, 2)), 0) FROM bronze.order_items)::NUMERIC(14, 2) AS bronze_value,
        (SELECT COALESCE(SUM(freight_value), 0) FROM silver.order_items)::NUMERIC(14, 2) AS silver_value,
        (SELECT COALESCE(SUM(total_freight), 0) FROM gold.fact_order_delivery)::NUMERIC(14, 2) AS gold_value
)
SELECT
    metric_name,
    bronze_value,
    silver_value,
    gold_value,
    (bronze_value - silver_value)::NUMERIC(14, 2) AS diff_bronze_silver,
    (silver_value - gold_value)::NUMERIC(14, 2) AS diff_silver_gold,
    (bronze_value - gold_value)::NUMERIC(14, 2) AS diff_bronze_gold,
    CASE
        WHEN bronze_value = silver_value
         AND silver_value = gold_value
         AND bronze_value = gold_value
            THEN 'OK'
        ELSE 'MISMATCH'
    END AS status
FROM metrics;
