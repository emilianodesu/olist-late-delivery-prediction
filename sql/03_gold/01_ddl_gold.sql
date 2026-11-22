-- Milestone M4: Gold Layer Dimensional DDL (Star Schema: 4 Dimensions + 2 Facts)
-- Idempotent DDL compatible with both psql and psycopg multi-statement execution.

-- 1. Date Dimension (ISO-8601 day_of_week: 1=Monday .. 7=Sunday)
CREATE TABLE IF NOT EXISTS gold.dim_date (
    date_key INTEGER PRIMARY KEY,
    full_date DATE NOT NULL UNIQUE,
    year INTEGER NOT NULL,
    quarter INTEGER NOT NULL,
    month INTEGER NOT NULL,
    day INTEGER NOT NULL,
    day_of_week INTEGER NOT NULL,
    is_weekend BOOLEAN NOT NULL,
    year_month CHAR(7) NOT NULL,
    CONSTRAINT chk_gold_dim_date_key_range
        CHECK (date_key >= 19000101),
    CONSTRAINT chk_gold_dim_date_quarter
        CHECK (quarter BETWEEN 1 AND 4),
    CONSTRAINT chk_gold_dim_date_month
        CHECK (month BETWEEN 1 AND 12),
    CONSTRAINT chk_gold_dim_date_day
        CHECK (day BETWEEN 1 AND 31),
    CONSTRAINT chk_gold_dim_date_isodow
        CHECK (day_of_week BETWEEN 1 AND 7),
    CONSTRAINT chk_gold_dim_date_year_month_fmt
        CHECK (year_month ~ '^\d{4}-\d{2}$')
);

-- 2. Product Dimension
CREATE TABLE IF NOT EXISTS gold.dim_product (
    product_key BIGSERIAL PRIMARY KEY,
    product_id VARCHAR(32) NOT NULL UNIQUE,
    category_name_pt TEXT,
    category_name_en TEXT NOT NULL DEFAULT 'unknown',
    weight_g NUMERIC(10, 2),
    length_cm NUMERIC(10, 2),
    height_cm NUMERIC(10, 2),
    width_cm NUMERIC(10, 2),
    volume_cm3 NUMERIC(22, 6),
    photos_qty INTEGER,
    CONSTRAINT chk_gold_dim_product_cat_en_nonempty
        CHECK (char_length(category_name_en) > 0),
    CONSTRAINT chk_gold_dim_product_weight_nonneg
        CHECK (weight_g IS NULL OR weight_g >= 0),
    CONSTRAINT chk_gold_dim_product_length_nonneg
        CHECK (length_cm IS NULL OR length_cm >= 0),
    CONSTRAINT chk_gold_dim_product_height_nonneg
        CHECK (height_cm IS NULL OR height_cm >= 0),
    CONSTRAINT chk_gold_dim_product_width_nonneg
        CHECK (width_cm IS NULL OR width_cm >= 0),
    CONSTRAINT chk_gold_dim_product_volume_nonneg
        CHECK (volume_cm3 IS NULL OR volume_cm3 >= 0),
    CONSTRAINT chk_gold_dim_product_photos_nonneg
        CHECK (photos_qty IS NULL OR photos_qty >= 0)
);

-- 3. Seller Dimension
CREATE TABLE IF NOT EXISTS gold.dim_seller (
    seller_key BIGSERIAL PRIMARY KEY,
    seller_id VARCHAR(32) NOT NULL UNIQUE,
    seller_zip_code_prefix CHAR(5),
    seller_city TEXT,
    seller_state CHAR(2),
    CONSTRAINT chk_gold_dim_seller_zip_len
        CHECK (seller_zip_code_prefix IS NULL OR char_length(seller_zip_code_prefix) = 5),
    CONSTRAINT chk_gold_dim_seller_state_fmt
        CHECK (seller_state IS NULL OR seller_state ~ '^[A-Z]{2}$')
);

-- 4. Location Dimension (IBGE 5 official Brazilian macro-regions)
CREATE TABLE IF NOT EXISTS gold.dim_location (
    location_key BIGSERIAL PRIMARY KEY,
    zip_code_prefix CHAR(5) NOT NULL,
    city TEXT NOT NULL,
    state CHAR(2) NOT NULL,
    region VARCHAR(2) NOT NULL,
    CONSTRAINT uq_gold_dim_location_zip_city_state
        UNIQUE (zip_code_prefix, city, state),
    CONSTRAINT chk_gold_dim_location_zip_len
        CHECK (char_length(zip_code_prefix) = 5),
    CONSTRAINT chk_gold_dim_location_city_nonempty
        CHECK (char_length(city) > 0),
    CONSTRAINT chk_gold_dim_location_state_fmt
        CHECK (state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_gold_dim_location_region
        CHECK (region IN ('N', 'NE', 'CO', 'SE', 'S'))
);

-- 5. Order Items Fact (Grain: 1 row per item; 100% parity with silver.order_items)
-- Deliberately has NO FK referencing gold.fact_order_delivery so PK fault-injection
-- tests can drop fact_order_delivery's PK cleanly without CASCADE.
CREATE TABLE IF NOT EXISTS gold.fact_order_items (
    order_id VARCHAR(32) NOT NULL,
    order_item_id INTEGER NOT NULL,
    purchase_date_key INTEGER NOT NULL REFERENCES gold.dim_date (date_key),
    approved_date_key INTEGER REFERENCES gold.dim_date (date_key),
    product_key BIGINT NOT NULL REFERENCES gold.dim_product (product_key),
    seller_key BIGINT NOT NULL REFERENCES gold.dim_seller (seller_key),
    customer_location_key BIGINT REFERENCES gold.dim_location (location_key),
    seller_location_key BIGINT REFERENCES gold.dim_location (location_key),
    shipping_limit_date TIMESTAMP,
    price NUMERIC(10, 2) NOT NULL,
    freight_value NUMERIC(10, 2) NOT NULL,
    item_total_value NUMERIC(12, 2) NOT NULL,
    PRIMARY KEY (order_id, order_item_id),
    CONSTRAINT chk_gold_fact_order_items_item_id_pos
        CHECK (order_item_id >= 1),
    CONSTRAINT chk_gold_fact_order_items_price_nonneg
        CHECK (price >= 0),
    CONSTRAINT chk_gold_fact_order_items_freight_nonneg
        CHECK (freight_value >= 0),
    CONSTRAINT chk_gold_fact_order_items_total_nonneg
        CHECK (item_total_value >= 0)
);

-- 6. Order Delivery Fact (Grain: 1 row per order; 100% parity with silver.orders)
-- Keeps order_id as the ONLY PK/UNIQUE constraint and defers evaluable NOT NULL /
-- cross-column target consistency checks to sql/04_quality/01_dq_checks.sql.
CREATE TABLE IF NOT EXISTS gold.fact_order_delivery (
    order_id VARCHAR(32) PRIMARY KEY,
    customer_id VARCHAR(32) NOT NULL,
    purchase_date_key INTEGER NOT NULL REFERENCES gold.dim_date (date_key),
    approved_date_key INTEGER REFERENCES gold.dim_date (date_key),
    estimated_date_key INTEGER REFERENCES gold.dim_date (date_key),
    delivered_date_key INTEGER REFERENCES gold.dim_date (date_key),
    customer_location_key BIGINT REFERENCES gold.dim_location (location_key),
    primary_seller_key BIGINT REFERENCES gold.dim_seller (seller_key),
    primary_seller_location_key BIGINT REFERENCES gold.dim_location (location_key),
    order_purchase_timestamp TIMESTAMP,
    order_approved_at TIMESTAMP,
    order_estimated_delivery_date TIMESTAMP,
    order_delivered_carrier_date TIMESTAMP,
    order_delivered_customer_date TIMESTAMP,
    promised_days_from_approval INTEGER,
    approval_delay_hours NUMERIC(10, 2),
    item_count INTEGER NOT NULL DEFAULT 0,
    distinct_product_count INTEGER NOT NULL DEFAULT 0,
    seller_count INTEGER NOT NULL DEFAULT 0,
    is_multi_seller BOOLEAN NOT NULL DEFAULT FALSE,
    total_price NUMERIC(12, 2) DEFAULT 0.00,
    total_freight NUMERIC(12, 2) DEFAULT 0.00,
    total_order_value NUMERIC(12, 2) DEFAULT 0.00,
    freight_ratio NUMERIC(14, 6) DEFAULT 0.000000,
    total_weight_g NUMERIC(14, 2) DEFAULT 0.00,
    max_item_weight_g NUMERIC(12, 2) DEFAULT 0.00,
    total_volume_cm3 NUMERIC(24, 6) DEFAULT 0.000000,
    primary_category_en TEXT NOT NULL DEFAULT 'unknown',
    customer_state CHAR(2),
    customer_region VARCHAR(2),
    primary_seller_id VARCHAR(32),
    primary_seller_state CHAR(2),
    distinct_seller_state_count INTEGER NOT NULL DEFAULT 0,
    is_interstate BOOLEAN NOT NULL DEFAULT FALSE,
    route_state_pair VARCHAR(16),
    order_status VARCHAR(32) NOT NULL,
    is_evaluable BOOLEAN NOT NULL,
    exclusion_reason VARCHAR(64) NOT NULL,
    has_carrier_date_anomaly BOOLEAN NOT NULL,
    is_late INTEGER,
    delay_days INTEGER,
    CONSTRAINT chk_gold_fact_order_delivery_item_count_nonneg
        CHECK (item_count >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_distinct_prod_nonneg
        CHECK (distinct_product_count >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_seller_count_nonneg
        CHECK (seller_count >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_total_price_nonneg
        CHECK (total_price IS NULL OR total_price >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_total_freight_nonneg
        CHECK (total_freight IS NULL OR total_freight >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_total_value_nonneg
        CHECK (total_order_value IS NULL OR total_order_value >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_freight_ratio_nonneg
        CHECK (freight_ratio IS NULL OR freight_ratio >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_total_weight_nonneg
        CHECK (total_weight_g IS NULL OR total_weight_g >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_max_weight_nonneg
        CHECK (max_item_weight_g IS NULL OR max_item_weight_g >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_total_volume_nonneg
        CHECK (total_volume_cm3 IS NULL OR total_volume_cm3 >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_primary_cat_nonempty
        CHECK (char_length(primary_category_en) > 0),
    CONSTRAINT chk_gold_fact_order_delivery_cust_state_fmt
        CHECK (customer_state IS NULL OR customer_state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_gold_fact_order_delivery_cust_region
        CHECK (customer_region IS NULL OR customer_region IN ('N', 'NE', 'CO', 'SE', 'S')),
    CONSTRAINT chk_gold_fact_order_delivery_seller_state_fmt
        CHECK (primary_seller_state IS NULL OR primary_seller_state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_gold_fact_order_delivery_seller_states_nonneg
        CHECK (distinct_seller_state_count >= 0),
    CONSTRAINT chk_gold_fact_order_delivery_excl_reason
        CHECK (
            exclusion_reason IN (
                'not_approved',
                'no_items',
                'not_delivered_status',
                'missing_delivery_date',
                'missing_estimated_date',
                'impossible_seq_approved_before_purchase',
                'impossible_seq_delivered_before_approved',
                'impossible_seq_estimated_before_approved',
                'evaluable'
            )
        ),
    CONSTRAINT chk_gold_fact_order_delivery_is_late_domain
        CHECK (is_late IS NULL OR is_late IN (0, 1))
);

-- Indexes for analytical, PIT modeling, and reconciliation queries
CREATE INDEX IF NOT EXISTS idx_gold_dim_date_year_month
    ON gold.dim_date (year_month);

CREATE INDEX IF NOT EXISTS idx_gold_dim_product_category_en
    ON gold.dim_product (category_name_en);

CREATE INDEX IF NOT EXISTS idx_gold_dim_seller_state
    ON gold.dim_seller (seller_state);

CREATE INDEX IF NOT EXISTS idx_gold_dim_location_state_region
    ON gold.dim_location (state, region);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_purchase_date_key
    ON gold.fact_order_items (purchase_date_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_approved_date_key
    ON gold.fact_order_items (approved_date_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_product_key
    ON gold.fact_order_items (product_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_seller_key
    ON gold.fact_order_items (seller_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_cust_loc_key
    ON gold.fact_order_items (customer_location_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_items_sel_loc_key
    ON gold.fact_order_items (seller_location_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_eval_approved
    ON gold.fact_order_delivery (is_evaluable, order_approved_at, order_id);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_exclusion
    ON gold.fact_order_delivery (exclusion_reason);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_primary_seller
    ON gold.fact_order_delivery (primary_seller_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_cust_loc
    ON gold.fact_order_delivery (customer_location_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_sel_loc
    ON gold.fact_order_delivery (primary_seller_location_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_dates
    ON gold.fact_order_delivery (purchase_date_key, approved_date_key, estimated_date_key, delivered_date_key);

CREATE INDEX IF NOT EXISTS idx_gold_fact_order_delivery_route
    ON gold.fact_order_delivery (route_state_pair);
