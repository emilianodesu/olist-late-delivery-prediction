-- Milestone M3: Silver Layer Typed DDL, Constraints & Exclusion Audit Table
-- Idempotent DDL compatible with both psql and psycopg multi-statement execution.

CREATE TABLE IF NOT EXISTS silver.customers (
    customer_id VARCHAR(32) PRIMARY KEY,
    customer_unique_id VARCHAR(32),
    customer_zip_code_prefix CHAR(5),
    customer_city TEXT,
    customer_state CHAR(2),
    CONSTRAINT chk_silver_customers_zip_len
        CHECK (customer_zip_code_prefix IS NULL OR char_length(customer_zip_code_prefix) = 5),
    CONSTRAINT chk_silver_customers_state_fmt
        CHECK (customer_state IS NULL OR customer_state ~ '^[A-Z]{2}$')
);

CREATE TABLE IF NOT EXISTS silver.sellers (
    seller_id VARCHAR(32) PRIMARY KEY,
    seller_zip_code_prefix CHAR(5),
    seller_city TEXT,
    seller_state CHAR(2),
    CONSTRAINT chk_silver_sellers_zip_len
        CHECK (seller_zip_code_prefix IS NULL OR char_length(seller_zip_code_prefix) = 5),
    CONSTRAINT chk_silver_sellers_state_fmt
        CHECK (seller_state IS NULL OR seller_state ~ '^[A-Z]{2}$')
);

CREATE TABLE IF NOT EXISTS silver.products (
    product_id VARCHAR(32) PRIMARY KEY,
    product_category_name TEXT,
    category_name_en TEXT NOT NULL DEFAULT 'unknown',
    product_name_length INTEGER,
    product_description_length INTEGER,
    product_photos_qty INTEGER,
    product_weight_g NUMERIC(10, 2),
    product_length_cm NUMERIC(10, 2),
    product_height_cm NUMERIC(10, 2),
    product_width_cm NUMERIC(10, 2),
    CONSTRAINT chk_silver_products_category_en_nonempty
        CHECK (char_length(category_name_en) > 0),
    CONSTRAINT chk_silver_products_name_len_nonneg
        CHECK (product_name_length IS NULL OR product_name_length >= 0),
    CONSTRAINT chk_silver_products_desc_len_nonneg
        CHECK (product_description_length IS NULL OR product_description_length >= 0),
    CONSTRAINT chk_silver_products_photos_nonneg
        CHECK (product_photos_qty IS NULL OR product_photos_qty >= 0),
    CONSTRAINT chk_silver_products_weight_nonneg
        CHECK (product_weight_g IS NULL OR product_weight_g >= 0),
    CONSTRAINT chk_silver_products_length_nonneg
        CHECK (product_length_cm IS NULL OR product_length_cm >= 0),
    CONSTRAINT chk_silver_products_height_nonneg
        CHECK (product_height_cm IS NULL OR product_height_cm >= 0),
    CONSTRAINT chk_silver_products_width_nonneg
        CHECK (product_width_cm IS NULL OR product_width_cm >= 0)
);

CREATE TABLE IF NOT EXISTS silver.orders (
    order_id VARCHAR(32) PRIMARY KEY,
    customer_id VARCHAR(32) NOT NULL REFERENCES silver.customers (customer_id),
    order_status VARCHAR(32) NOT NULL,
    order_purchase_timestamp TIMESTAMP NOT NULL,
    order_approved_at TIMESTAMP,
    order_delivered_carrier_date TIMESTAMP,
    order_delivered_customer_date TIMESTAMP,
    order_estimated_delivery_date TIMESTAMP,
    CONSTRAINT chk_silver_orders_status_nonempty
        CHECK (char_length(order_status) > 0)
);

CREATE TABLE IF NOT EXISTS silver.order_items (
    order_id VARCHAR(32) NOT NULL REFERENCES silver.orders (order_id),
    order_item_id INTEGER NOT NULL,
    product_id VARCHAR(32) NOT NULL REFERENCES silver.products (product_id),
    seller_id VARCHAR(32) NOT NULL REFERENCES silver.sellers (seller_id),
    shipping_limit_date TIMESTAMP,
    price NUMERIC(10, 2) NOT NULL,
    freight_value NUMERIC(10, 2) NOT NULL,
    PRIMARY KEY (order_id, order_item_id),
    CONSTRAINT chk_silver_order_items_item_id_pos
        CHECK (order_item_id >= 1),
    CONSTRAINT chk_silver_order_items_price_nonneg
        CHECK (price >= 0),
    CONSTRAINT chk_silver_order_items_freight_nonneg
        CHECK (freight_value >= 0)
);

CREATE TABLE IF NOT EXISTS silver.order_audit (
    order_id VARCHAR(32) PRIMARY KEY REFERENCES silver.orders (order_id),
    has_approved_at BOOLEAN NOT NULL,
    has_items BOOLEAN NOT NULL,
    is_delivered_status BOOLEAN NOT NULL,
    has_delivery_date BOOLEAN NOT NULL,
    has_estimated_date BOOLEAN NOT NULL,
    seq_approved_before_purchase BOOLEAN NOT NULL,
    seq_delivered_before_approved BOOLEAN NOT NULL,
    seq_estimated_before_approved BOOLEAN NOT NULL,
    has_carrier_date_anomaly BOOLEAN NOT NULL,
    is_evaluable BOOLEAN NOT NULL,
    exclusion_reason VARCHAR(64) NOT NULL,
    CONSTRAINT chk_silver_order_audit_reason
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
    CONSTRAINT chk_silver_order_audit_evaluable_consistency
        CHECK (is_evaluable = (exclusion_reason = 'evaluable'))
);

CREATE INDEX IF NOT EXISTS idx_silver_customers_location
    ON silver.customers (customer_zip_code_prefix, customer_city, customer_state);

CREATE INDEX IF NOT EXISTS idx_silver_sellers_location
    ON silver.sellers (seller_zip_code_prefix, seller_city, seller_state);

CREATE INDEX IF NOT EXISTS idx_silver_products_category_en
    ON silver.products (category_name_en);

CREATE INDEX IF NOT EXISTS idx_silver_orders_customer_id
    ON silver.orders (customer_id);

CREATE INDEX IF NOT EXISTS idx_silver_orders_status
    ON silver.orders (order_status);

CREATE INDEX IF NOT EXISTS idx_silver_orders_approved_at
    ON silver.orders (order_approved_at);

CREATE INDEX IF NOT EXISTS idx_silver_order_items_product_id
    ON silver.order_items (product_id);

CREATE INDEX IF NOT EXISTS idx_silver_order_items_seller_id
    ON silver.order_items (seller_id);

CREATE INDEX IF NOT EXISTS idx_silver_order_audit_evaluable
    ON silver.order_audit (is_evaluable, exclusion_reason);
