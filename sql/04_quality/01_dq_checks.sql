-- Milestone M5: Automated Data Quality Assertion Suite
-- Pure PostgreSQL PL/pgSQL DO $$ block compatible with both psycopg and psql (-v ON_ERROR_STOP=1).

DO $$
DECLARE
    v_count BIGINT;
    v_bronze_cnt BIGINT;
    v_silver_cnt BIGINT;
    v_gold_cnt BIGINT;
    v_audit_cnt BIGINT;
    v_view_cnt BIGINT;
    v_eval_cnt BIGINT;
    v_excl_cnt BIGINT;
    v_view_total BIGINT;
    v_view_eval BIGINT;
    v_view_excl BIGINT;
BEGIN
    -- =========================================================================
    -- 1. Primary Key & Unique Key Uniqueness (NULLs + GROUP BY HAVING COUNT > 1)
    -- =========================================================================

    -- silver.customers (customer_id)
    SELECT COUNT(*) INTO v_count FROM silver.customers WHERE customer_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.customers PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT customer_id FROM silver.customers GROUP BY customer_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.customers PK duplicate]: % violation(s)', v_count;
    END IF;

    -- silver.sellers (seller_id)
    SELECT COUNT(*) INTO v_count FROM silver.sellers WHERE seller_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.sellers PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT seller_id FROM silver.sellers GROUP BY seller_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.sellers PK duplicate]: % violation(s)', v_count;
    END IF;

    -- silver.products (product_id)
    SELECT COUNT(*) INTO v_count FROM silver.products WHERE product_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.products PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT product_id FROM silver.products GROUP BY product_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.products PK duplicate]: % violation(s)', v_count;
    END IF;

    -- silver.orders (order_id)
    SELECT COUNT(*) INTO v_count FROM silver.orders WHERE order_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.orders PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT order_id FROM silver.orders GROUP BY order_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.orders PK duplicate]: % violation(s)', v_count;
    END IF;

    -- silver.order_items (order_id, order_item_id)
    SELECT COUNT(*) INTO v_count
    FROM silver.order_items
    WHERE order_id IS NULL OR order_item_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_items PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT order_id, order_item_id
        FROM silver.order_items
        GROUP BY order_id, order_item_id
        HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_items PK duplicate]: % violation(s)', v_count;
    END IF;

    -- silver.order_audit (order_id)
    SELECT COUNT(*) INTO v_count FROM silver.order_audit WHERE order_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_audit PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT order_id FROM silver.order_audit GROUP BY order_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_audit PK duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.dim_date (date_key & full_date)
    SELECT COUNT(*) INTO v_count FROM gold.dim_date WHERE date_key IS NULL OR full_date IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_date key null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT date_key FROM gold.dim_date GROUP BY date_key HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_date PK duplicate]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT full_date FROM gold.dim_date GROUP BY full_date HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_date full_date duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.dim_product (product_key & product_id)
    SELECT COUNT(*) INTO v_count FROM gold.dim_product WHERE product_key IS NULL OR product_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_product key null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT product_key FROM gold.dim_product GROUP BY product_key HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_product PK duplicate]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT product_id FROM gold.dim_product GROUP BY product_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_product product_id duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.dim_seller (seller_key & seller_id)
    SELECT COUNT(*) INTO v_count FROM gold.dim_seller WHERE seller_key IS NULL OR seller_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_seller key null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT seller_key FROM gold.dim_seller GROUP BY seller_key HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_seller PK duplicate]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT seller_id FROM gold.dim_seller GROUP BY seller_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_seller seller_id duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.dim_location (location_key & (zip_code_prefix, city, state))
    SELECT COUNT(*) INTO v_count
    FROM gold.dim_location
    WHERE location_key IS NULL OR zip_code_prefix IS NULL OR city IS NULL OR state IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_location key null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT location_key FROM gold.dim_location GROUP BY location_key HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_location PK duplicate]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT zip_code_prefix, city, state
        FROM gold.dim_location
        GROUP BY zip_code_prefix, city, state
        HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_location natural key duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.fact_order_items (order_id, order_item_id)
    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items
    WHERE order_id IS NULL OR order_item_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT order_id, order_item_id
        FROM gold.fact_order_items
        GROUP BY order_id, order_item_id
        HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items PK duplicate]: % violation(s)', v_count;
    END IF;

    -- gold.fact_order_delivery (order_id)
    SELECT COUNT(*) INTO v_count FROM gold.fact_order_delivery WHERE order_id IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_delivery PK null]: % violation(s)', v_count;
    END IF;
    SELECT COUNT(*) INTO v_count FROM (
        SELECT order_id FROM gold.fact_order_delivery GROUP BY order_id HAVING COUNT(*) > 1
    ) dup;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_delivery PK duplicate]: % violation(s)', v_count;
    END IF;

    -- =========================================================================
    -- 2. Foreign Key / Orphan Checks & dim_location Domain Validation
    -- =========================================================================

    -- Silver FKs
    SELECT COUNT(*) INTO v_count
    FROM silver.orders o
    WHERE NOT EXISTS (SELECT 1 FROM silver.customers c WHERE c.customer_id = o.customer_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.orders -> silver.customers orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM silver.order_items oi
    WHERE NOT EXISTS (SELECT 1 FROM silver.orders o WHERE o.order_id = oi.order_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_items -> silver.orders orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM silver.order_items oi
    WHERE NOT EXISTS (SELECT 1 FROM silver.products p WHERE p.product_id = oi.product_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_items -> silver.products orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM silver.order_items oi
    WHERE NOT EXISTS (SELECT 1 FROM silver.sellers s WHERE s.seller_id = oi.seller_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_items -> silver.sellers orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM silver.order_audit oa
    WHERE NOT EXISTS (SELECT 1 FROM silver.orders o WHERE o.order_id = oa.order_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_audit -> silver.orders orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM silver.orders o
    WHERE NOT EXISTS (SELECT 1 FROM silver.order_audit oa WHERE oa.order_id = o.order_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.orders missing silver.order_audit]: % violation(s)', v_count;
    END IF;

    -- Gold fact_order_items FKs
    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items foi
    WHERE NOT EXISTS (SELECT 1 FROM gold.fact_order_delivery fod WHERE fod.order_id = foi.order_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items -> fact_order_delivery orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items foi
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = foi.purchase_date_key)
       OR (foi.approved_date_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = foi.approved_date_key));
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items -> dim_date orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items foi
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_product dp WHERE dp.product_key = foi.product_key)
       OR NOT EXISTS (SELECT 1 FROM gold.dim_seller ds WHERE ds.seller_key = foi.seller_key);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items -> dim_product/dim_seller orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items foi
    WHERE (foi.customer_location_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_location dl WHERE dl.location_key = foi.customer_location_key))
       OR (foi.seller_location_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_location dl WHERE dl.location_key = foi.seller_location_key));
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_items -> dim_location orphan]: % violation(s)', v_count;
    END IF;

    -- Gold fact_order_delivery FKs
    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery fod
    WHERE NOT EXISTS (SELECT 1 FROM silver.orders o WHERE o.order_id = fod.order_id)
       OR NOT EXISTS (SELECT 1 FROM silver.customers c WHERE c.customer_id = fod.customer_id);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_delivery -> silver.orders/customers orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery fod
    WHERE NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = fod.purchase_date_key)
       OR (fod.approved_date_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = fod.approved_date_key))
       OR (fod.estimated_date_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = fod.estimated_date_key))
       OR (fod.delivered_date_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_date dd WHERE dd.date_key = fod.delivered_date_key));
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_delivery -> dim_date orphan]: % violation(s)', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery fod
    WHERE (fod.customer_location_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_location dl WHERE dl.location_key = fod.customer_location_key))
       OR (fod.primary_seller_location_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_location dl WHERE dl.location_key = fod.primary_seller_location_key))
       OR (fod.primary_seller_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM gold.dim_seller ds WHERE ds.seller_key = fod.primary_seller_key));
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.fact_order_delivery -> dim_location/dim_seller orphan]: % violation(s)', v_count;
    END IF;

    -- gold.dim_location domain checks (IBGE 5 regions + state/zip/city validity)
    SELECT COUNT(*) INTO v_count
    FROM gold.dim_location
    WHERE region IS NULL
       OR region NOT IN ('N', 'NE', 'CO', 'SE', 'S')
       OR state IS NULL
       OR state !~ '^[A-Z]{2}$'
       OR zip_code_prefix IS NULL
       OR char_length(zip_code_prefix) <> 5
       OR city IS NULL
       OR char_length(city) = 0;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [gold.dim_location domain/region]: % violation(s)', v_count;
    END IF;

    -- =========================================================================
    -- 3. Exact 0.00 Layer Reconciliation & Raw Row-Count / Audit Parity
    -- =========================================================================

    SELECT COUNT(*) INTO v_count FROM gold.vw_layer_reconciliation;
    IF v_count <> 7 THEN
        RAISE EXCEPTION 'DQ check failed [vw_layer_reconciliation row count]: expected 7, got %', v_count;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.vw_layer_reconciliation
    WHERE status <> 'OK'
       OR diff_bronze_silver <> 0.00
       OR diff_silver_gold <> 0.00
       OR diff_bronze_gold <> 0.00
       OR bronze_value IS NULL
       OR silver_value IS NULL
       OR gold_value IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [vw_layer_reconciliation mismatch]: % metric(s) not OK/0.00', v_count;
    END IF;

    -- Raw COUNT(*) parity across Bronze / Silver / Gold (catches duplicates masked by COUNT(DISTINCT))
    SELECT COUNT(*) INTO v_bronze_cnt FROM bronze.orders;
    SELECT COUNT(*) INTO v_silver_cnt FROM silver.orders;
    SELECT COUNT(*) INTO v_audit_cnt FROM silver.order_audit;
    SELECT COUNT(*) INTO v_gold_cnt FROM gold.fact_order_delivery;
    IF v_bronze_cnt = 0
       OR v_bronze_cnt <> v_silver_cnt
       OR v_silver_cnt <> v_audit_cnt
       OR v_silver_cnt <> v_gold_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [orders raw count parity]: bronze=%, silver=%, audit=%, gold=%',
            v_bronze_cnt, v_silver_cnt, v_audit_cnt, v_gold_cnt;
    END IF;

    SELECT COUNT(*) INTO v_bronze_cnt FROM bronze.order_items;
    SELECT COUNT(*) INTO v_silver_cnt FROM silver.order_items;
    SELECT COUNT(*) INTO v_gold_cnt FROM gold.fact_order_items;
    IF v_bronze_cnt = 0
       OR v_bronze_cnt <> v_silver_cnt
       OR v_silver_cnt <> v_gold_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [order_items raw count parity]: bronze=%, silver=%, gold=%',
            v_bronze_cnt, v_silver_cnt, v_gold_cnt;
    END IF;

    SELECT COUNT(*) INTO v_bronze_cnt FROM bronze.customers;
    SELECT COUNT(*) INTO v_silver_cnt FROM silver.customers;
    IF v_bronze_cnt = 0 OR v_bronze_cnt <> v_silver_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [customers raw count parity]: bronze=%, silver=%',
            v_bronze_cnt, v_silver_cnt;
    END IF;

    SELECT COUNT(*) INTO v_bronze_cnt FROM bronze.products;
    SELECT COUNT(*) INTO v_silver_cnt FROM silver.products;
    SELECT COUNT(*) INTO v_gold_cnt FROM gold.dim_product;
    IF v_bronze_cnt = 0
       OR v_bronze_cnt <> v_silver_cnt
       OR v_silver_cnt <> v_gold_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [products/dim_product parity]: bronze=%, silver=%, gold=%',
            v_bronze_cnt, v_silver_cnt, v_gold_cnt;
    END IF;

    SELECT COUNT(*) INTO v_bronze_cnt FROM bronze.sellers;
    SELECT COUNT(*) INTO v_silver_cnt FROM silver.sellers;
    SELECT COUNT(*) INTO v_gold_cnt FROM gold.dim_seller;
    IF v_bronze_cnt = 0
       OR v_bronze_cnt <> v_silver_cnt
       OR v_silver_cnt <> v_gold_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [sellers/dim_seller parity]: bronze=%, silver=%, gold=%',
            v_bronze_cnt, v_silver_cnt, v_gold_cnt;
    END IF;

    -- 1:1 audit flag parity between silver.order_audit and gold.fact_order_delivery
    SELECT COUNT(*) INTO v_count
    FROM silver.order_audit oa
    FULL OUTER JOIN gold.fact_order_delivery fod
        ON fod.order_id = oa.order_id
    WHERE oa.order_id IS NULL
       OR fod.order_id IS NULL
       OR oa.is_evaluable IS DISTINCT FROM fod.is_evaluable
       OR oa.exclusion_reason IS DISTINCT FROM fod.exclusion_reason
       OR oa.has_carrier_date_anomaly IS DISTINCT FROM fod.has_carrier_date_anomaly;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [silver.order_audit <-> fact_order_delivery parity]: % mismatch(es)', v_count;
    END IF;

    -- =========================================================================
    -- 4. Zero Invalid NULLs on Evaluable Rows & Non-Negative Metric Domains
    --    (Explicitly permits order_delivered_carrier_date IS NULL)
    -- =========================================================================

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery
    WHERE is_evaluable = TRUE
      AND (
          order_id IS NULL
          OR customer_id IS NULL
          OR purchase_date_key IS NULL
          OR approved_date_key IS NULL
          OR estimated_date_key IS NULL
          OR delivered_date_key IS NULL
          OR customer_location_key IS NULL
          OR primary_seller_key IS NULL
          OR primary_seller_location_key IS NULL
          OR order_purchase_timestamp IS NULL
          OR order_approved_at IS NULL
          OR order_estimated_delivery_date IS NULL
          -- order_delivered_carrier_date is intentionally NOT checked here (legitimately nullable)
          OR order_delivered_customer_date IS NULL
          OR promised_days_from_approval IS NULL
          OR approval_delay_hours IS NULL
          OR item_count IS NULL
          OR distinct_product_count IS NULL
          OR seller_count IS NULL
          OR is_multi_seller IS NULL
          OR total_price IS NULL
          OR total_freight IS NULL
          OR total_order_value IS NULL
          OR freight_ratio IS NULL
          OR total_weight_g IS NULL
          OR max_item_weight_g IS NULL
          OR total_volume_cm3 IS NULL
          OR primary_category_en IS NULL
          OR char_length(primary_category_en) = 0
          OR customer_state IS NULL
          OR customer_region IS NULL
          OR customer_region NOT IN ('N', 'NE', 'CO', 'SE', 'S')
          OR primary_seller_id IS NULL
          OR primary_seller_state IS NULL
          OR distinct_seller_state_count IS NULL
          OR is_interstate IS NULL
          OR route_state_pair IS NULL
          OR order_status IS NULL
          OR order_status <> 'delivered'
          OR is_evaluable IS NOT TRUE
          OR exclusion_reason IS NULL
          OR exclusion_reason <> 'evaluable'
          OR has_carrier_date_anomaly IS NULL
          OR is_late IS NULL
          OR delay_days IS NULL
          OR item_count < 1
          OR distinct_product_count < 1
          OR seller_count < 1
          OR distinct_seller_state_count < 1
          OR is_multi_seller IS DISTINCT FROM (seller_count > 1)
          OR promised_days_from_approval < 0
          OR approval_delay_hours < 0
          OR (
              distinct_seller_state_count > 1
              AND route_state_pair IS DISTINCT FROM ('MULTI->' || customer_state)
          )
          OR (
              distinct_seller_state_count = 1
              AND route_state_pair IS DISTINCT FROM (primary_seller_state || '->' || customer_state)
          )
      );
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [evaluable rows invalid NULLs/domain]: % violation(s)', v_count;
    END IF;

    -- Non-negative numeric metrics & derived-metric consistency across all rows of fact_order_delivery
    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery
    WHERE item_count < 0
       OR distinct_product_count < 0
       OR seller_count < 0
       OR distinct_seller_state_count < 0
       OR total_price IS NULL
       OR total_freight IS NULL
       OR total_order_value IS NULL
       OR freight_ratio IS NULL
       OR total_price < 0
       OR total_freight < 0
       OR total_order_value < 0
       OR freight_ratio < 0
       OR total_weight_g < 0
       OR max_item_weight_g < 0
       OR total_volume_cm3 < 0
       OR total_order_value IS DISTINCT FROM (total_price + total_freight)::NUMERIC(12, 2)
       OR (
           total_price = 0
           AND freight_ratio IS DISTINCT FROM 0.000000::NUMERIC(14, 6)
       )
       OR (
           total_price > 0
           AND freight_ratio IS DISTINCT FROM ROUND((total_freight / total_price)::NUMERIC, 6)::NUMERIC(14, 6)
       );
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [fact_order_delivery negative/derived metrics]: % violation(s)', v_count;
    END IF;

    -- Non-negative & additive total check across all rows of fact_order_items
    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_items
    WHERE price < 0
       OR freight_value < 0
       OR item_total_value < 0
       OR item_total_value IS DISTINCT FROM (price + freight_value)::NUMERIC(12, 2);
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [fact_order_items negative/total mismatch]: % violation(s)', v_count;
    END IF;

    -- =========================================================================
    -- 5. Non-Evaluable Target & Exclusion Reason Rules
    -- =========================================================================

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery
    WHERE is_evaluable IS NOT TRUE
      AND (
          is_late IS NOT NULL
          OR delay_days IS NOT NULL
          OR exclusion_reason = 'evaluable'
          OR exclusion_reason NOT IN (
              'not_approved',
              'no_items',
              'not_delivered_status',
              'missing_delivery_date',
              'missing_estimated_date',
              'impossible_seq_approved_before_purchase',
              'impossible_seq_delivered_before_approved',
              'impossible_seq_estimated_before_approved'
          )
      );
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [non-evaluable target/exclusion rule]: % violation(s)', v_count;
    END IF;

    -- =========================================================================
    -- 6. is_late & delay_days Consistency on Evaluable Orders
    -- =========================================================================

    SELECT COUNT(*) INTO v_count
    FROM gold.fact_order_delivery
    WHERE is_evaluable = TRUE
      AND (
          is_late IS NULL
          OR is_late NOT IN (0, 1)
          OR delay_days IS NULL
          OR is_late IS DISTINCT FROM (delay_days > 0)::INTEGER
          OR is_late IS DISTINCT FROM (order_delivered_customer_date::date > order_estimated_delivery_date::date)::INTEGER
          OR delay_days IS DISTINCT FROM (order_delivered_customer_date::date - order_estimated_delivery_date::date)
      );
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [is_late / delay_days consistency]: % violation(s)', v_count;
    END IF;

    -- =========================================================================
    -- 7. Modeling & Audit View Parity
    -- =========================================================================

    SELECT COUNT(*) INTO v_view_cnt FROM gold.vw_orders_modeling_base;
    SELECT COUNT(*) FILTER (WHERE is_evaluable), COUNT(*) FILTER (WHERE NOT is_evaluable)
    INTO v_eval_cnt, v_excl_cnt
    FROM gold.fact_order_delivery;

    IF v_view_cnt <> v_eval_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [vw_orders_modeling_base parity]: view=%, evaluable=%',
            v_view_cnt, v_eval_cnt;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.vw_orders_modeling_base
    WHERE is_late IS NULL
       OR delay_days IS NULL
       OR order_approved_at IS NULL
       OR order_delivered_customer_date IS NULL;
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [vw_orders_modeling_base invalid NULLs]: % violation(s)', v_count;
    END IF;

    SELECT
        COALESCE(SUM(total_orders), 0)::BIGINT,
        COALESCE(SUM(evaluable_orders), 0)::BIGINT,
        COALESCE(SUM(excluded_orders), 0)::BIGINT
    INTO v_view_total, v_view_eval, v_view_excl
    FROM gold.vw_monthly_delay_audit;

    IF v_view_total <> (v_eval_cnt + v_excl_cnt)
       OR v_view_eval <> v_eval_cnt
       OR v_view_excl <> v_excl_cnt THEN
        RAISE EXCEPTION
            'DQ check failed [vw_monthly_delay_audit totals parity]: view=(%, %, %), fact=(%, %, %)',
            v_view_total, v_view_eval, v_view_excl,
            (v_eval_cnt + v_excl_cnt), v_eval_cnt, v_excl_cnt;
    END IF;

    SELECT COUNT(*) INTO v_count
    FROM gold.vw_monthly_delay_audit
    WHERE total_orders <> (evaluable_orders + excluded_orders)
       OR total_orders < approved_orders
       OR approved_orders < evaluable_orders
       OR excluded_orders <> (
           excl_not_approved
           + excl_no_items
           + excl_not_delivered_status
           + excl_missing_delivery_date
           + excl_missing_estimated_date
           + excl_impossible_seq_approved_before_purchase
           + excl_impossible_seq_delivered_before_approved
           + excl_impossible_seq_estimated_before_approved
       );
    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [vw_monthly_delay_audit row sum/hierarchy mismatch]: % month(s)', v_count;
    END IF;

    -- =========================================================================
    -- 8. bronze.ingestion_log Completeness (Normalized Latest Entry per Table)
    -- =========================================================================

    WITH expected_tables(norm_table, live_count) AS (
        VALUES
            ('orders', (SELECT COUNT(*) FROM bronze.orders)),
            ('order_items', (SELECT COUNT(*) FROM bronze.order_items)),
            ('products', (SELECT COUNT(*) FROM bronze.products)),
            ('sellers', (SELECT COUNT(*) FROM bronze.sellers)),
            ('customers', (SELECT COUNT(*) FROM bronze.customers)),
            ('category_translation', (SELECT COUNT(*) FROM bronze.category_translation))
    ),
    latest_logs AS (
        SELECT DISTINCT ON (REGEXP_REPLACE(TRIM(table_name), '^bronze\.', ''))
            REGEXP_REPLACE(TRIM(table_name), '^bronze\.', '') AS norm_table,
            source_file,
            row_count,
            file_sha256
        FROM bronze.ingestion_log
        ORDER BY
            REGEXP_REPLACE(TRIM(table_name), '^bronze\.', ''),
            loaded_at DESC,
            log_id DESC
    )
    SELECT COUNT(*) INTO v_count
    FROM expected_tables et
    LEFT JOIN latest_logs ll
        ON ll.norm_table = et.norm_table
    WHERE ll.norm_table IS NULL
       OR ll.row_count IS NULL
       OR ll.row_count <= 0
       OR ll.row_count <> et.live_count
       OR ll.source_file IS NULL
       OR char_length(TRIM(ll.source_file)) = 0
       OR ll.file_sha256 IS NULL
       OR ll.file_sha256 !~ '^[0-9a-fA-F]{64}$';

    IF v_count > 0 THEN
        RAISE EXCEPTION 'DQ check failed [bronze.ingestion_log completeness]: % table(s) invalid or missing', v_count;
    END IF;
END $$;
