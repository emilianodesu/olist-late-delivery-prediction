# Diccionario de Datos — Data Warehouse de Olist (Equipo 10)

**Proyecto:** *Predicción temprana de entregas tardías en Olist* (Equipo 10)
**Motor:** PostgreSQL 16 (`postgres:16-alpine`) — Base de datos `olist_dw`
**Arquitectura:** Medallón (`bronze` → `silver` → `gold`) con auditoría de exclusiones 100 % conciliada, esquema estrella en Gold y exportación reproducible en Parquet/CSV.

---

## 1. Resumen de Arquitectura Medallón y Alcance

El Data Warehouse integra los datos transaccionales de Olist en tres capas:

1. **Capa Bronze (`bronze`):** 6 tablas crudas en `TEXT` sin pérdida (ingesta idempotente vía `TRUNCATE` + `COPY ... FROM STDIN` desde los 6 CSV requeridos de los 9 incluidos en el archivo de Kaggle `olistbr/brazilian-ecommerce`) más la tabla de auditoría de ingesta `bronze.ingestion_log` con SHA-256 del archivo origen.
2. **Capa Silver (`silver`):** 6 tablas relacionales tipificadas y normalizadas con claves primarias (`PK`), claves foráneas (`FK`), restricciones `CHECK` y la tabla `silver.order_audit` que cubre el **100 % de los pedidos** para garantizar conciliación exacta contra Bronze.
3. **Capa Gold (`gold`):** Modelo dimensional en estrella compuesto por **4 dimensiones** (`gold.dim_date`, `gold.dim_product`, `gold.dim_seller`, `gold.dim_location`), **2 tablas de hechos** (`gold.fact_order_items` y `gold.fact_order_delivery`) y **3 vistas de handoff** (`gold.vw_orders_modeling_base`, `gold.vw_monthly_delay_audit`, `gold.vw_layer_reconciliation`) para desbloquear al equipo de Modelado (Regresión Logística, Árbol de Decisión y baseline de `promised_days_from_approval`) y al equipo de EDA/Simulación (simulación diaria de capacidad de revisión al 10 %).

---

## 2. Capa Bronze (`bronze`) — Tablas Crudas y Log de Ingesta

Todas las tablas de datos crudos almacenan columnas en tipo `TEXT` con limpieza de BOM UTF-8 (`utf-8-sig`) durante `COPY`, sin `PK` ni `FK` para preservar la fidelidad 1:1 con los CSV originales.

### 2.1 `bronze.orders`
- **Archivo origen:** `data/raw/olist_orders_dataset.csv`
- **Granularidad (Grain):** 1 fila por registro crudo de pedido en Olist.

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `TEXT` | — | Identificador del pedido (crudo). |
| `customer_id` | `TEXT` | — | Identificador por pedido del cliente. |
| `order_status` | `TEXT` | — | Estado del pedido (`delivered`, `shipped`, `canceled`, etc.). |
| `order_purchase_timestamp` | `TEXT` | — | Fecha/hora de compra en texto crudo. |
| `order_approved_at` | `TEXT` | — | Fecha/hora de aprobación del pago en texto crudo. |
| `order_delivered_carrier_date` | `TEXT` | — | Fecha/hora de entrega al transportista en texto crudo. |
| `order_delivered_customer_date` | `TEXT` | — | Fecha/hora de entrega al cliente final en texto crudo. |
| `order_estimated_delivery_date` | `TEXT` | — | Fecha estimada prometida al cliente en texto crudo. |

### 2.2 `bronze.order_items`
- **Archivo origen:** `data/raw/olist_order_items_dataset.csv`
- **Granularidad (Grain):** 1 fila por artículo (`order_item_id`) dentro de un pedido (`order_id`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `TEXT` | — | Identificador del pedido. |
| `order_item_id` | `TEXT` | — | Índice secuencial del artículo dentro del pedido. |
| `product_id` | `TEXT` | — | Identificador del producto. |
| `seller_id` | `TEXT` | — | Identificador del vendedor. |
| `shipping_limit_date` | `TEXT` | — | Fecha límite de envío del vendedor al transportista. |
| `price` | `TEXT` | — | Precio del artículo en texto crudo. |
| `freight_value` | `TEXT` | — | Costo de flete asignado al artículo en texto crudo. |

### 2.3 `bronze.products`
- **Archivo origen:** `data/raw/olist_products_dataset.csv`
- **Granularidad (Grain):** 1 fila por producto único (`product_id`).
- **Nota de esquema:** Se preservan exactamente los errores ortográficos originales del CSV de Kaggle (`product_name_lenght` y `product_description_lenght`) para compatibilidad directa con `COPY`. Se corrigen en `silver.products`.

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `product_id` | `TEXT` | — | Identificador del producto. |
| `product_category_name` | `TEXT` | — | Nombre de categoría en portugués. |
| `product_name_lenght` | `TEXT` | — | Longitud del nombre del producto (ortografía original de Kaggle). |
| `product_description_lenght` | `TEXT` | — | Longitud de la descripción del producto (ortografía original de Kaggle). |
| `product_photos_qty` | `TEXT` | — | Cantidad de fotos publicadas del producto. |
| `product_weight_g` | `TEXT` | — | Peso del producto en gramos. |
| `product_length_cm` | `TEXT` | — | Largo del producto en centímetros. |
| `product_height_cm` | `TEXT` | — | Alto del producto en centímetros. |
| `product_width_cm` | `TEXT` | — | Ancho del producto en centímetros. |

### 2.4 `bronze.sellers`
- **Archivo origen:** `data/raw/olist_sellers_dataset.csv`
- **Granularidad (Grain):** 1 fila por vendedor (`seller_id`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `seller_id` | `TEXT` | — | Identificador del vendedor. |
| `seller_zip_code_prefix` | `TEXT` | — | Prefijo postal brasileño (5 dígitos CEP en bruto). |
| `seller_city` | `TEXT` | — | Ciudad del vendedor en texto crudo. |
| `seller_state` | `TEXT` | — | Estado (UF) del vendedor en texto crudo. |

### 2.5 `bronze.customers`
- **Archivo origen:** `data/raw/olist_customers_dataset.csv`
- **Granularidad (Grain):** 1 fila por registro de cliente-pedido (`customer_id`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `customer_id` | `TEXT` | — | Identificador de cliente asignado a cada pedido. |
| `customer_unique_id` | `TEXT` | — | Identificador único persistente del comprador entre pedidos. |
| `customer_zip_code_prefix` | `TEXT` | — | Prefijo postal brasileño del cliente en bruto. |
| `customer_city` | `TEXT` | — | Ciudad del cliente en texto crudo. |
| `customer_state` | `TEXT` | — | Estado (UF) del cliente en texto crudo. |

### 2.6 `bronze.category_translation`
- **Archivo origen:** `data/raw/product_category_name_translation.csv`
- **Granularidad (Grain):** 1 fila por mapeo de categoría portugués → inglés.

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `product_category_name` | `TEXT` | — | Nombre de categoría en portugués. |
| `product_category_name_english` | `TEXT` | — | Traducción de categoría al inglés. |

### 2.7 `bronze.ingestion_log`
- **Origen:** Generada por `scripts/load_bronze.py` dentro de la misma transacción por tabla.
- **Granularidad (Grain):** 1 fila por ejecución de carga por tabla Bronze (bitácora append-only).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `log_id` | `BIGSERIAL` | `PRIMARY KEY` | Identificador autoincremental del evento de ingesta. |
| `table_name` | `TEXT` | `NOT NULL` | Nombre calificado de la tabla cargada (e.g., `bronze.orders`). |
| `source_file` | `TEXT` | `NOT NULL` | Nombre del archivo CSV origen cargado. |
| `loaded_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Marca temporal UTC de finalización de la carga. |
| `row_count` | `BIGINT` | `NOT NULL` | Conteo verificado de filas cargadas (`SELECT COUNT(*)`). |
| `file_sha256` | `CHAR(64)` | `NOT NULL` | Hash SHA-256 hexadecimal del archivo CSV origen en disco. |

---

## 3. Capa Silver (`silver`) — Esquema Tipificado, Limpieza y Auditoría

La capa Silver se carga idempotente e íntegramente dentro de una transacción (`BEGIN; ... COMMIT;`) en `sql/02_silver/02_load_silver.sql` mediante `TRUNCATE TABLE ... CASCADE` seguido de inserciones tipificadas:
- **Timestamps:** Conversión segura de cadenas vacías con `NULLIF(TRIM(...), '')::TIMESTAMP`.
- **Montos y medidas:** Conversión a `NUMERIC(10, 2)` y enteros (`::NUMERIC::INTEGER` para tolerar cadenas tipo `'40.0'` en `products` y `order_item_id`).
- **Códigos postales:** Relleno con ceros a la izquierda `LPAD(..., 5, '0')` en `CHAR(5)`.
- **Estados (UF) y ciudades:** Estados normalizados a 2 letras mayúsculas `UPPER(TRIM(...))` (`^[A-Z]{2}$`); ciudades normalizadas a minúsculas con espacios múltiples colapsados (`LOWER(TRIM(REGEXP_REPLACE(..., '\s+', ' ', 'g')))`).
- **Traducción de categorías:** `LEFT JOIN` contra mapeo deduplicado de `bronze.category_translation`, con respaldo `'unknown'` cuando falta categoría o traducción.

### 3.1 `silver.customers`
- **Granularidad (Grain):** 1 fila por `customer_id` (100 % de `bronze.customers`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `customer_id` | `VARCHAR(32)` | `PRIMARY KEY` | Identificador del cliente por pedido. |
| `customer_unique_id` | `VARCHAR(32)` | — | Identificador único del comprador. |
| `customer_zip_code_prefix` | `CHAR(5)` | `CHECK (IS NULL OR char_length = 5)` | Prefijo postal CEP de 5 dígitos. |
| `customer_city` | `TEXT` | — | Ciudad normalizada en minúsculas. |
| `customer_state` | `CHAR(2)` | `CHECK (IS NULL OR ~ '^[A-Z]{2}$')` | Sigla UF de 2 caracteres en mayúsculas. |

### 3.2 `silver.sellers`
- **Granularidad (Grain):** 1 fila por `seller_id` (100 % de `bronze.sellers`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `seller_id` | `VARCHAR(32)` | `PRIMARY KEY` | Identificador único del vendedor. |
| `seller_zip_code_prefix` | `CHAR(5)` | `CHECK (IS NULL OR char_length = 5)` | Prefijo postal CEP de 5 dígitos. |
| `seller_city` | `TEXT` | — | Ciudad normalizada en minúsculas. |
| `seller_state` | `CHAR(2)` | `CHECK (IS NULL OR ~ '^[A-Z]{2}$')` | Sigla UF de 2 caracteres en mayúsculas. |

### 3.3 `silver.products`
- **Granularidad (Grain):** 1 fila por `product_id` (100 % de `bronze.products`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `product_id` | `VARCHAR(32)` | `PRIMARY KEY` | Identificador único del producto. |
| `product_category_name` | `TEXT` | — | Categoría original normalizada en portugués. |
| `category_name_en` | `TEXT` | `NOT NULL DEFAULT 'unknown'`, `CHECK (char_length > 0)` | Categoría en inglés vía `LEFT JOIN` (respaldo `'unknown'`). |
| `product_name_length` | `INTEGER` | `CHECK (IS NULL OR >= 0)` | Longitud del nombre del producto (ortografía corregida). |
| `product_description_length` | `INTEGER` | `CHECK (IS NULL OR >= 0)` | Longitud de la descripción (ortografía corregida). |
| `product_photos_qty` | `INTEGER` | `CHECK (IS NULL OR >= 0)` | Cantidad de fotos. |
| `product_weight_g` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Peso en gramos. |
| `product_length_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Largo en cm. |
| `product_height_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Alto en cm. |
| `product_width_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Ancho en cm. |

### 3.4 `silver.orders`
- **Granularidad (Grain):** 1 fila por `order_id` (100 % de `bronze.orders`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `VARCHAR(32)` | `PRIMARY KEY` | Identificador único del pedido. |
| `customer_id` | `VARCHAR(32)` | `NOT NULL REFERENCES silver.customers(customer_id)` | Clave foránea al cliente del pedido. |
| `order_status` | `VARCHAR(32)` | `NOT NULL`, `CHECK (char_length > 0)` | Estado normalizado en minúsculas. |
| `order_purchase_timestamp` | `TIMESTAMP` | `NOT NULL` | Marca temporal de compra. |
| `order_approved_at` | `TIMESTAMP` | — | Marca temporal de aprobación del pago. |
| `order_delivered_carrier_date` | `TIMESTAMP` | — | Marca temporal de despacho al transportista. |
| `order_delivered_customer_date` | `TIMESTAMP` | — | Marca temporal de entrega al cliente. |
| `order_estimated_delivery_date` | `TIMESTAMP` | — | Fecha estimada de entrega (nullable para auditar `missing_estimated_date`). |

### 3.5 `silver.order_items`
- **Granularidad (Grain):** 1 fila por línea `(order_id, order_item_id)` (100 % de `bronze.order_items`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `VARCHAR(32)` | `NOT NULL REFERENCES silver.orders(order_id)`, `PK part 1` | Pedido asociado. |
| `order_item_id` | `INTEGER` | `NOT NULL`, `CHECK (>= 1)`, `PK part 2` | Número de línea del artículo dentro del pedido. |
| `product_id` | `VARCHAR(32)` | `NOT NULL REFERENCES silver.products(product_id)` | Producto vendido. |
| `seller_id` | `VARCHAR(32)` | `NOT NULL REFERENCES silver.sellers(seller_id)` | Vendedor del artículo. |
| `shipping_limit_date` | `TIMESTAMP` | — | Fecha límite de envío para este artículo. |
| `price` | `NUMERIC(10, 2)` | `NOT NULL`, `CHECK (>= 0)` | Precio unitario del artículo (BRL). |
| `freight_value` | `NUMERIC(10, 2)` | `NOT NULL`, `CHECK (>= 0)` | Valor del flete del artículo (BRL). |

### 3.6 `silver.order_audit`
- **Granularidad (Grain):** 1 fila por `order_id` (100 % de `silver.orders`, conservando pedidos excluidos para conciliación total con Bronze).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `VARCHAR(32)` | `PRIMARY KEY REFERENCES silver.orders(order_id)` | Pedido auditado. |
| `has_approved_at` | `BOOLEAN` | `NOT NULL` | `order_approved_at IS NOT NULL`. |
| `has_items` | `BOOLEAN` | `NOT NULL` | El pedido tiene al menos 1 fila en `silver.order_items`. |
| `is_delivered_status` | `BOOLEAN` | `NOT NULL` | `order_status = 'delivered'`. |
| `has_delivery_date` | `BOOLEAN` | `NOT NULL` | `order_delivered_customer_date IS NOT NULL`. |
| `has_estimated_date` | `BOOLEAN` | `NOT NULL` | `order_estimated_delivery_date IS NOT NULL`. |
| `seq_approved_before_purchase` | `BOOLEAN` | `NOT NULL` | `order_approved_at < order_purchase_timestamp`. |
| `seq_delivered_before_approved` | `BOOLEAN` | `NOT NULL` | `order_delivered_customer_date < order_approved_at`. |
| `seq_estimated_before_approved` | `BOOLEAN` | `NOT NULL` | `order_estimated_delivery_date < order_approved_at`. |
| `has_carrier_date_anomaly` | `BOOLEAN` | `NOT NULL` | Bandera **informativa, no excluyente** (ver §3.7). |
| `is_evaluable` | `BOOLEAN` | `NOT NULL`, `CHECK (is_evaluable = (exclusion_reason = 'evaluable'))` | `TRUE` solo cuando pasa todas las reglas de elegibilidad. |
| `exclusion_reason` | `VARCHAR(64)` | `NOT NULL`, `CHECK IN (...)` | Motivo jerárquico único asignado al pedido. |

### 3.7 Reglas Jerárquicas de Exclusión (9 Niveles) y Bandera `has_carrier_date_anomaly`

`silver.order_audit.exclusion_reason` se asigna evaluando las condiciones en **estricto orden descendente de prioridad** (la primera falla determina el motivo único de exclusión):

| Prioridad | `exclusion_reason` | Regla de evaluación | `is_evaluable` |
|---|---|---|---|
| 1 | `not_approved` | `order_approved_at IS NULL` | `FALSE` |
| 2 | `no_items` | `0` artículos asociados en `silver.order_items` | `FALSE` |
| 3 | `not_delivered_status` | `order_status <> 'delivered'` | `FALSE` |
| 4 | `missing_delivery_date` | `order_delivered_customer_date IS NULL` | `FALSE` |
| 5 | `missing_estimated_date` | `order_estimated_delivery_date IS NULL` | `FALSE` |
| 6 | `impossible_seq_approved_before_purchase` | `order_approved_at < order_purchase_timestamp` | `FALSE` |
| 7 | `impossible_seq_delivered_before_approved` | `order_delivered_customer_date < order_approved_at` | `FALSE` |
| 8 | `impossible_seq_estimated_before_approved` | `order_estimated_delivery_date < order_approved_at` | `FALSE` |
| 9 | `evaluable` | Supera todas las validaciones anteriores | `TRUE` |

**Regla de `has_carrier_date_anomaly` (informativa, NO excluyente):**
Se marca `TRUE` si `(order_status = 'delivered' AND order_delivered_carrier_date IS NULL)` o si `order_delivered_carrier_date IS NOT NULL` presenta inversión cronológica (`carrier < purchase`, `carrier < approved` o `delivered_customer < carrier`). **Nunca excluye un pedido por sí sola**, porque `order_delivered_carrier_date` ocurre después de la aprobación y existen pedidos entregados válidos sin marca de transportista.

---

## 4. Capa Gold (`gold`) — Modelo Dimensional (Estrella)

### 4.1 Dimensiones

#### `gold.dim_date`
- **Granularidad (Grain):** 1 fila por día calendario en el rango `[MIN, MAX]` de todas las marcas temporales de `silver.orders`.

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `date_key` | `INTEGER` | `PRIMARY KEY`, `CHECK (>= 19000101)` | Clave sustituta formato `YYYYMMDD`. |
| `full_date` | `DATE` | `NOT NULL UNIQUE` | Fecha calendario exacta. |
| `year` | `INTEGER` | `NOT NULL` | Año calendario. |
| `quarter` | `INTEGER` | `NOT NULL`, `CHECK (1..4)` | Trimestre calendario. |
| `month` | `INTEGER` | `NOT NULL`, `CHECK (1..12)` | Mes calendario. |
| `day` | `INTEGER` | `NOT NULL`, `CHECK (1..31)` | Día del mes. |
| `day_of_week` | `INTEGER` | `NOT NULL`, `CHECK (1..7)` | Día ISO-8601 (`ISODOW`: `1`=Lunes .. `7`=Domingo). |
| `is_weekend` | `BOOLEAN` | `NOT NULL` | `TRUE` si `day_of_week IN (6, 7)`. |
| `year_month` | `CHAR(7)` | `NOT NULL`, `CHECK (~ '^\d{4}-\d{2}$')` | Año-mes formato `YYYY-MM`. |

#### `gold.dim_product`
- **Granularidad (Grain):** 1 fila por `product_id` (100 % de `silver.products`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `product_key` | `BIGSERIAL` | `PRIMARY KEY` | Clave sustituta del producto. |
| `product_id` | `VARCHAR(32)` | `NOT NULL UNIQUE` | Clave de negocio del producto. |
| `category_name_pt` | `TEXT` | — | Categoría en portugués. |
| `category_name_en` | `TEXT` | `NOT NULL DEFAULT 'unknown'`, `CHECK (char_length > 0)` | Categoría en inglés. |
| `weight_g` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Peso en gramos. |
| `length_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Largo en cm. |
| `height_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Alto en cm. |
| `width_cm` | `NUMERIC(10, 2)` | `CHECK (IS NULL OR >= 0)` | Ancho en cm. |
| `volume_cm3` | `NUMERIC(22, 6)` | `CHECK (IS NULL OR >= 0)` | Volumen calculado (`length_cm * height_cm * width_cm`). |
| `photos_qty` | `INTEGER` | `CHECK (IS NULL OR >= 0)` | Cantidad de fotos. |

#### `gold.dim_seller`
- **Granularidad (Grain):** 1 fila por `seller_id` (100 % de `silver.sellers`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `seller_key` | `BIGSERIAL` | `PRIMARY KEY` | Clave sustituta del vendedor. |
| `seller_id` | `VARCHAR(32)` | `NOT NULL UNIQUE` | Clave de negocio del vendedor. |
| `seller_zip_code_prefix` | `CHAR(5)` | `CHECK (IS NULL OR char_length = 5)` | Prefijo postal CEP. |
| `seller_city` | `TEXT` | — | Ciudad normalizada del vendedor. |
| `seller_state` | `CHAR(2)` | `CHECK (IS NULL OR ~ '^[A-Z]{2}$')` | Estado (UF) del vendedor. |

#### `gold.dim_location`
- **Granularidad (Grain):** 1 fila por combinación única `(zip_code_prefix, city, state)` observada en `silver.customers` y `silver.sellers` donde `state IS NOT NULL` (coalescing de CEP nulo a `'00000'` y ciudad nula a `'unknown'`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `location_key` | `BIGSERIAL` | `PRIMARY KEY` | Clave sustituta de ubicación. |
| `zip_code_prefix` | `CHAR(5)` | `NOT NULL`, `CHECK (char_length = 5)`, `UNIQUE(zip, city, state)` | Prefijo postal de 5 dígitos. |
| `city` | `TEXT` | `NOT NULL`, `CHECK (char_length > 0)`, `UNIQUE(zip, city, state)` | Ciudad normalizada. |
| `state` | `CHAR(2)` | `NOT NULL`, `CHECK (~ '^[A-Z]{2}$')`, `UNIQUE(zip, city, state)` | Sigla UF brasileña. |
| `region` | `VARCHAR(2)` | `NOT NULL`, `CHECK IN ('N', 'NE', 'CO', 'SE', 'S')` | Macro-región oficial IBGE. |

**Mapeo oficial IBGE de las 27 Unidades Federativas (UF) a las 5 Macro-Regiones:**

| Código `region` | Nombre de Macro-Región | Estados (UF) incluidos | Cantidad |
|---|---|---|---|
| `N` | Norte | `AC`, `AP`, `AM`, `PA`, `RO`, `RR`, `TO` | 7 |
| `NE` | Nordeste | `AL`, `BA`, `CE`, `MA`, `PB`, `PE`, `PI`, `RN`, `SE` | 9 |
| `CO` | Centro-Oeste | `DF`, `GO`, `MT`, `MS` | 4 |
| `SE` | Sudeste | `ES`, `MG`, `RJ`, `SP` | 4 |
| `S` | Sul | `PR`, `RS`, `SC` | 3 |

---

### 4.2 Tablas de Hechos

#### `gold.fact_order_items`
- **Granularidad (Grain):** 1 fila por artículo dentro de un pedido `(order_id, order_item_id)` (paridad 100 % con `silver.order_items`).

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `VARCHAR(32)` | `NOT NULL`, `PK part 1` | Identificador del pedido. |
| `order_item_id` | `INTEGER` | `NOT NULL`, `CHECK (>= 1)`, `PK part 2` | Número secuencial del artículo. |
| `purchase_date_key` | `INTEGER` | `NOT NULL REFERENCES gold.dim_date(date_key)` | Fecha de compra (`YYYYMMDD`). |
| `approved_date_key` | `INTEGER` | `REFERENCES gold.dim_date(date_key)` | Fecha de aprobación (`YYYYMMDD`, nullable). |
| `product_key` | `BIGINT` | `NOT NULL REFERENCES gold.dim_product(product_key)` | FK a `dim_product`. |
| `seller_key` | `BIGINT` | `NOT NULL REFERENCES gold.dim_seller(seller_key)` | FK a `dim_seller`. |
| `customer_location_key` | `BIGINT` | `REFERENCES gold.dim_location(location_key)` | FK a ubicación del cliente. |
| `seller_location_key` | `BIGINT` | `REFERENCES gold.dim_location(location_key)` | FK a ubicación del vendedor. |
| `shipping_limit_date` | `TIMESTAMP` | — | Fecha límite de envío del artículo. |
| `price` | `NUMERIC(10, 2)` | `NOT NULL`, `CHECK (>= 0)` | Precio del artículo. |
| `freight_value` | `NUMERIC(10, 2)` | `NOT NULL`, `CHECK (>= 0)` | Flete del artículo. |
| `item_total_value` | `NUMERIC(12, 2)` | `NOT NULL`, `CHECK (>= 0)` | `price + freight_value`. |

#### `gold.fact_order_delivery`
- **Granularidad (Grain):** 1 fila por `order_id` (paridad 100 % con `silver.orders` y `silver.order_audit`). Agrega previamente los artículos de `silver.order_items` para evitar explosión cartesiana (*fan-out*) en pedidos multi-artículo o multi-vendedor.

| Columna | Tipo PostgreSQL | Restricciones | Descripción |
|---|---|---|---|
| `order_id` | `VARCHAR(32)` | `PRIMARY KEY` | Identificador único del pedido. |
| `customer_id` | `VARCHAR(32)` | `NOT NULL` | Identificador del cliente del pedido. |
| `purchase_date_key` | `INTEGER` | `NOT NULL REFERENCES gold.dim_date(date_key)` | Clave fecha de compra. |
| `approved_date_key` | `INTEGER` | `REFERENCES gold.dim_date(date_key)` | Clave fecha de aprobación. |
| `estimated_date_key` | `INTEGER` | `REFERENCES gold.dim_date(date_key)` | Clave fecha estimada de entrega. |
| `delivered_date_key` | `INTEGER` | `REFERENCES gold.dim_date(date_key)` | Clave fecha real de entrega al cliente. |
| `customer_location_key` | `BIGINT` | `REFERENCES gold.dim_location(location_key)` | Ubicación del cliente. |
| `primary_seller_key` | `BIGINT` | `REFERENCES gold.dim_seller(seller_key)` | Vendedor principal (resolución determinista). |
| `primary_seller_location_key` | `BIGINT` | `REFERENCES gold.dim_location(location_key)` | Ubicación del vendedor principal. |
| `order_purchase_timestamp` | `TIMESTAMP` | — | Timestamp de compra. |
| `order_approved_at` | `TIMESTAMP` | — | Timestamp de aprobación del pago. |
| `order_estimated_delivery_date` | `TIMESTAMP` | — | Fecha estimada prometida. |
| `order_delivered_carrier_date` | `TIMESTAMP` | — | Fecha de entrega al transportista (**legítimamente nullable incluso en `is_evaluable = TRUE`**). |
| `order_delivered_customer_date` | `TIMESTAMP` | — | Fecha de entrega real al cliente. |
| `promised_days_from_approval` | `INTEGER` | — | Días calendario prometidos: `order_estimated_delivery_date::date - order_approved_at::date`. |
| `approval_delay_hours` | `NUMERIC(10, 2)` | — | Horas transcurridas entre compra y aprobación (redondeo 2 decimales). |
| `item_count` | `INTEGER` | `NOT NULL DEFAULT 0`, `CHECK (>= 0)` | Número total de artículos en el pedido. |
| `distinct_product_count` | `INTEGER` | `NOT NULL DEFAULT 0`, `CHECK (>= 0)` | Cantidad de `product_id` distintos. |
| `seller_count` | `INTEGER` | `NOT NULL DEFAULT 0`, `CHECK (>= 0)` | Cantidad de `seller_id` distintos. |
| `is_multi_seller` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | `TRUE` si `seller_count > 1`. |
| `total_price` | `NUMERIC(12, 2)` | `DEFAULT 0.00`, `CHECK (>= 0)` | Suma de `price` de todos los artículos. |
| `total_freight` | `NUMERIC(12, 2)` | `DEFAULT 0.00`, `CHECK (>= 0)` | Suma de `freight_value` de todos los artículos. |
| `total_order_value` | `NUMERIC(12, 2)` | `DEFAULT 0.00`, `CHECK (>= 0)` | `total_price + total_freight`. |
| `freight_ratio` | `NUMERIC(14, 6)` | `DEFAULT 0.000000`, `CHECK (>= 0)` | `ROUND(total_freight / total_price, 6)` si `total_price > 0`, si no `0.000000`. |
| `total_weight_g` | `NUMERIC(14, 2)` | `DEFAULT 0.00`, `CHECK (>= 0)` | Suma de `product_weight_g` de los artículos (`COALESCE(..., 0)`). |
| `max_item_weight_g` | `NUMERIC(12, 2)` | `DEFAULT 0.00`, `CHECK (>= 0)` | Peso máximo individual entre los artículos. |
| `total_volume_cm3` | `NUMERIC(24, 6)` | `DEFAULT 0.000000`, `CHECK (>= 0)` | Suma del volumen (`l * h * w`) de los artículos. |
| `primary_category_en` | `TEXT` | `NOT NULL DEFAULT 'unknown'`, `CHECK (char_length > 0)` | Categoría con mayor `SUM(price)` en el pedido (desempate alfabético `ASC`). |
| `customer_state` | `CHAR(2)` | `CHECK (IS NULL OR ~ '^[A-Z]{2}$')` | Estado UF del cliente. |
| `customer_region` | `VARCHAR(2)` | `CHECK (IS NULL OR IN ('N','NE','CO','SE','S'))` | Macro-región IBGE del cliente. |
| `primary_seller_id` | `VARCHAR(32)` | — | ID del vendedor principal (resolución determinista). |
| `primary_seller_state` | `CHAR(2)` | `CHECK (IS NULL OR ~ '^[A-Z]{2}$')` | Estado UF del vendedor principal. |
| `distinct_seller_state_count` | `INTEGER` | `NOT NULL DEFAULT 0`, `CHECK (>= 0)` | Cantidad de estados UF distintos entre vendedores del pedido. |
| `is_interstate` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | `TRUE` si **cualquier** vendedor del pedido está en UF distinto al cliente. |
| `route_state_pair` | `VARCHAR(16)` | — | Ruta agregada (`'MULTI->' || customer_state` o `primary_seller_state || '->' || customer_state`). |
| `order_status` | `VARCHAR(32)` | `NOT NULL` | Estado del pedido. |
| `is_evaluable` | `BOOLEAN` | `NOT NULL` | Heredado 1:1 de `silver.order_audit`. |
| `exclusion_reason` | `VARCHAR(64)` | `NOT NULL`, `CHECK IN (...)` | Heredado 1:1 de `silver.order_audit`. |
| `has_carrier_date_anomaly` | `BOOLEAN` | `NOT NULL` | Heredado 1:1 de `silver.order_audit` (informativa, no excluyente). |
| `is_late` | `INTEGER` | `CHECK (IS NULL OR IN (0, 1))` | Variable objetivo binaria (ver §4.3). `NULL` si `is_evaluable = FALSE`. |
| `delay_days` | `INTEGER` | — | Días de retraso/adelanto (ver §4.3). `NULL` si `is_evaluable = FALSE`. |

### 4.3 Reglas de Negocio en `gold.fact_order_delivery`

1. **Resolución determinista multi-vendedor y multi-categoría:**
   - `primary_seller_id`: vendedor con mayor `SUM(price)` dentro del pedido; en caso de empate exacto, desempate determinista por menor `seller_id` (`seller_id ASC`).
   - `primary_category_en`: categoría con mayor `SUM(price)` dentro del pedido; desempate por `category_name_en ASC`; respaldo `'unknown'` si no hay artículos.
   - `is_interstate`: `COALESCE(BOOL_OR(s.seller_state <> c.customer_state), FALSE)` — es `TRUE` si **cualquier** vendedor del pedido opera en un estado diferente al del cliente (incluso si el vendedor principal coincide).
   - `route_state_pair`: `'MULTI->' || customer_state` cuando `distinct_seller_state_count > 1`; `primary_seller_state || '->' || customer_state` cuando `distinct_seller_state_count = 1`; `NULL` si `item_count = 0`.
2. **Cálculo de `freight_ratio`:**
   - `CASE WHEN total_price > 0 THEN ROUND(total_freight / total_price, 6) ELSE 0.000000 END`.
3. **Definición de variable objetivo `is_late` y `delay_days` (límite puntual en el mismo día / same-day boundary):**
   - `delay_days = (order_delivered_customer_date::date - order_estimated_delivery_date::date)` para `is_evaluable = TRUE` (`NULL` en excluidos). Valores negativos indican entrega anticipada; `0` indica entrega en la fecha estimada exacta; valores positivos indican días de retraso.
   - `is_late = (order_delivered_customer_date::date > order_estimated_delivery_date::date)::INTEGER` para `is_evaluable = TRUE` (`NULL` en excluidos). La comparación estricta `>` sobre fecha calendario garantiza que las entregas realizadas **el mismo día (`same day` / `mismo día`)** que `order_estimated_delivery_date` son puntuales (`is_late = 0`), y solo las fechas estrictamente posteriores (`>`) se consideran tardías (`is_late = 1`).

---

## 5. Vistas de Handoff (`gold.vw_*`) y Snapshots Exportados (`data/exports/`)

El script `scripts/export_gold_handoff.py` exporta exactamente los siguientes **4 conjuntos** en formatos `.parquet` y `.csv` dentro de `data/exports/` (verificando conteo de filas, esquema de columnas y tipos numéricos):

| Basename en `data/exports/` | Origen en PostgreSQL | Archivos generados | Destinatario en Equipo 10 |
|---|---|---|---|
| `vw_orders_modeling_base` | `gold.vw_orders_modeling_base` | `vw_orders_modeling_base.parquet`, `vw_orders_modeling_base.csv` | Modelado y Simulación |
| `vw_monthly_delay_audit` | `gold.vw_monthly_delay_audit` | `vw_monthly_delay_audit.parquet`, `vw_monthly_delay_audit.csv` | EDA y Monitoreo |
| `vw_layer_reconciliation` | `gold.vw_layer_reconciliation` | `vw_layer_reconciliation.parquet`, `vw_layer_reconciliation.csv` | Auditoría / Conciliación |
| `bronze_ingestion_log` | `bronze.ingestion_log` (`ORDER BY log_id ASC`) | `bronze_ingestion_log.parquet`, `bronze_ingestion_log.csv` | Trazabilidad SHA-256 |

### 5.1 `gold.vw_orders_modeling_base` (30 columnas)
- **Granularidad:** 1 fila por pedido evaluable (`WHERE is_evaluable = TRUE`), ordenado determinísticamente por `order_approved_at ASC, order_id ASC`.
- **Columnas:** `order_id`, `customer_id`, `order_purchase_timestamp`, `order_approved_at`, `approval_year_month`, `order_estimated_delivery_date`, `promised_days_from_approval`, `approval_delay_hours`, `item_count`, `distinct_product_count`, `seller_count`, `is_multi_seller`, `total_price`, `total_freight`, `total_order_value`, `freight_ratio`, `total_weight_g`, `max_item_weight_g`, `total_volume_cm3`, `primary_category_en`, `customer_state`, `customer_region`, `primary_seller_id`, `primary_seller_state`, `distinct_seller_state_count`, `is_interstate`, `route_state_pair`, `order_delivered_customer_date`, `is_late`, `delay_days`.

### 5.2 `gold.vw_monthly_delay_audit` (18 columnas)
- **Granularidad:** 1 fila por `approval_year_month = COALESCE(TO_CHAR(order_approved_at, 'YYYY-MM'), 'UNAPPROVED')`, ordenado cronológicamente con `'UNAPPROVED'` al final.
- **Columnas:** `approval_year_month`, `total_orders`, `approved_orders`, `evaluable_orders`, `excluded_orders`, `excl_not_approved`, `excl_no_items`, `excl_not_delivered_status`, `excl_missing_delivery_date`, `excl_missing_estimated_date`, `excl_impossible_seq_approved_before_purchase`, `excl_impossible_seq_delivered_before_approved`, `excl_impossible_seq_estimated_before_approved`, `exclusion_rate`, `approved_exclusion_rate`, `late_orders`, `delay_rate`, `carrier_anomaly_orders`.

### 5.3 `gold.vw_layer_reconciliation` (8 columnas, 7 métricas)
- **Granularidad:** 1 fila por métrica (`order_count`, `order_item_count`, `total_item_price`, `total_freight_value`, `delivery_item_count`, `delivery_total_price`, `delivery_total_freight`).
- **Columnas:** `metric_name`, `bronze_value`, `silver_value`, `gold_value`, `diff_bronze_silver`, `diff_silver_gold`, `diff_bronze_gold`, `status` (`'OK'` cuando todas las capas coinciden con diferencia `0.00`, si no `'MISMATCH'`).

---

## 6. Contrato Explícito de No-Leakage y Point-in-Time (PIT)

Para evitar fuga de información (*data leakage*) en la predicción temprana al momento de aprobar el pago (`order_approved_at`), toda columna de `gold.vw_orders_modeling_base` y `gold.fact_order_delivery` queda clasificada contractualmente así:

| Categoría Contractual | Columnas | Uso Permitido / Prohibición |
|---|---|---|
| **Identificadores** | `order_id`, `customer_id` | Solo llaves de trazabilidad, partición determinista y desempate (`order_id ASC` en simulación). **No usar como features.** |
| **Predictores conocidos al aprobar (Sin Leakage)** | `order_purchase_timestamp`, `order_approved_at`, `approval_year_month`, `order_estimated_delivery_date`, `promised_days_from_approval`, `approval_delay_hours`, `item_count`, `distinct_product_count`, `seller_count`, `is_multi_seller`, `total_price`, `total_freight`, `total_order_value`, `freight_ratio`, `total_weight_g`, `max_item_weight_g`, `total_volume_cm3`, `primary_category_en`, `customer_state`, `customer_region`, `primary_seller_id`, `primary_seller_state`, `distinct_seller_state_count`, `is_interstate`, `route_state_pair` | Disponibles en `T = order_approved_at`. Aptos para ingeniería de atributos y entrenamiento de modelos. |
| **Corte Point-in-Time (PIT Cutoff ONLY)** | `order_delivered_customer_date` | **PROHIBIDO usarla como predictor de la fila actual.** Se incluye exclusivamente como fecha de observabilidad (*PIT cutoff*) para calcular tasas históricas de retraso por vendedor o ruta usando **solo pedidos previos ya entregados antes de aprobar el pedido actual** (`hist.order_delivered_customer_date < curr.order_approved_at`), aplicando tasa global + indicador de ausencia (*cold-start*) cuando no exista historial previo observable. |
| **Variables Objetivo (Labels)** | `is_late`, `delay_days` | Solo etiquetas de entrenamiento y evaluación. **Nunca incluir como predictores.** |
| **Columnas post-aprobación / auditoría EXCLUIDAS de `vw_orders_modeling_base`** | `order_delivered_carrier_date`, `has_carrier_date_anomaly`, `order_status`, `is_evaluable`, `exclusion_reason` | Omitidas intencionalmente de `gold.vw_orders_modeling_base` porque contienen información futura respecto a `order_approved_at` o metadatos de filtro. |
