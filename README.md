# Predicción Temprana de Entregas Tardías en Olist (Equipo 10)

Proyecto final de **Minería de Datos** (UNAM · IIMAS · Licenciatura en Ciencia de Datos, Semestre 2027-1) desarrollado bajo la metodología **CRISP-DM**. Integra un **Data Warehouse reproducible en PostgreSQL 16** (arquitectura Medallón **Bronze → Silver → Gold**), análisis exploratorio y preparación de variables *point-in-time* (PIT) sin fuga de datos, modelado con **validación temporal expansiva (7 folds)** y curvas de **sesgo–varianza**, simulación diaria al 10 %, explicabilidad con **Linear SHAP exacto** y artículo técnico en LaTeX.

### Mapa CRISP-DM del Repositorio

| Fase CRISP-DM | Entregable principal en el repositorio |
| :--- | :--- |
| **1. Comprensión del Negocio** | Propuesta, problema de cuota diaria al 10 % y artículo (`article/articulo_olist_equipo10.pdf`) |
| **2. Comprensión de los Datos** | `notebooks/01_exploracion_y_preparacion.ipynb`, `docs/eda.md`, `docs/data_dictionary.md`, `reports/eda/` |
| **3. Preparación de los Datos** | DW Medallón (`sql/`, `scripts/run_pipeline.py`), `scripts/build_features.py`, `notebooks/01_exploracion_y_preparacion.ipynb` (`data/features/orders_prepared_crisp.parquet`, `reports/prep/`) |
| **4. Modelado** | `scripts/train_models.py`, `docs/modeling.md`, `notebooks/02_modelado_evaluacion_y_explicabilidad.ipynb` (`reports/modeling/`, `reports/modeling_crisp/`) |
| **5. Evaluación y Explicabilidad** | Simulación diaria 10 %, curvas ROC/PR, matrices de confusión, lectura OLAP y Linear SHAP en `notebooks/02_modelado_evaluacion_y_explicabilidad.ipynb` (`reports/eval_crisp/`) |
| **6. Despliegue y Reporte** | Artículo LaTeX CRISP-DM (`article/articulo_olist_equipo10.tex` y `article/articulo_olist_equipo10.pdf`) y guía reproducible |

---

## 1. Arquitectura y Estructura del Repositorio (Data Warehouse)

- **Bronze (`bronze`):** 6 tablas crudas en `TEXT` cargadas idempotentemente (`TRUNCATE` + `COPY ... FROM STDIN`) más `bronze.ingestion_log` (conteos verificados y hash SHA-256).
- **Silver (`silver`):** 6 tablas tipificadas y normalizadas con PKs, FKs, traducción de categorías (`'unknown'` de respaldo) y `silver.order_audit` (cobertura del 100 % de pedidos y 9 niveles jerárquicos de exclusión).
- **Gold (`gold`):** Esquema estrella (`dim_date`, `dim_product`, `dim_seller`, `dim_location` con 5 macro-regiones IBGE, `fact_order_items`, `fact_order_delivery` con resolución multi-vendedor determinista y cero leakage) + 3 vistas de handoff y suite automatizada de calidad (`sql/04_quality/01_dq_checks.sql`).

```text
.
├── README.md
├── .env.example
├── .gitignore
├── docker-compose.yml
├── requirements.txt
├── article/
│   ├── articulo_olist_equipo10.tex  # Artículo final en LaTeX (formato dos columnas)
│   ├── articulo_olist_equipo10.pdf  # Artículo final compilado
│   └── references.bib               # Referencias bibliográficas
├── data/
│   ├── raw/                  # CSVs crudos de Olist (gitignored; .gitkeep rastreado)
│   ├── exports/              # Snapshots Parquet y CSV de Gold (.gitkeep rastreado)
│   ├── features/             # Features PIT regenerables (gitignored)
│   └── scores/               # Puntuaciones de riesgo (risk_scores.parquet)
├── docs/
│   ├── data_dictionary.md    # Diccionario completo, reglas de exclusión y contrato PIT/no-leakage
│   ├── eda.md                # Hallazgos del análisis exploratorio y cambio de régimen
│   └── modeling.md           # Documentación del experimento base de modelado y ablaciones
├── notebooks/
│   ├── 01_exploracion_y_preparacion.ipynb          # EDA, selección de variables y preparación CRISP-DM
│   └── 02_modelado_evaluacion_y_explicabilidad.ipynb # CV expansiva (7 folds), test, OLAP y Linear SHAP
├── reports/
│   ├── eda/                  # Tablas y gráficas del análisis exploratorio
│   ├── prep/                 # Inventario de selección y conjuntos de variables (feature_sets.json)
│   ├── modeling/             # Experimentos de scripts/train_*.py y comparativa de algoritmos
│   ├── modeling_crisp/       # Curvas sesgo-varianza y resultados de CV expansiva
│   └── eval_crisp/           # Evaluación en test, ROC/PR, autopsia de errores, OLAP y SHAP
├── scripts/
│   ├── download_olist.py      # Descarga vía API de Kaggle y verificación de los 6 CSV
│   ├── load_bronze.py         # Carga idempotente hacia bronze.* + SHA-256
│   ├── run_pipeline.py        # Orquestador end-to-end (init → bronze → silver → gold → DQ)
│   ├── export_gold_handoff.py # Exportación Parquet + CSV y verificación de lectura
│   ├── build_features.py      # Construcción de historial PIT (--check verifica 300 pedidos)
│   ├── train_models.py        # Entrenamiento base (Logística y Árbol) y risk_scores.parquet
│   ├── train_extra_models.py  # Comparativa complementaria (CART, ID3, RF, Bagging, Boosting)
│   ├── train_advanced_models.py # CatBoost, LightGBM, reentrenamiento mensual y variables recientes
│   └── quota_sensitivity.py   # Análisis de sensibilidad de cuota diaria
├── sql/
│   ├── 00_init/01_create_schemas.sql
│   ├── 01_bronze/01_ddl_bronze.sql
│   ├── 02_silver/01_ddl_silver.sql
│   ├── 02_silver/02_load_silver.sql
│   ├── 03_gold/01_ddl_gold.sql
│   ├── 03_gold/02_load_gold.sql
│   ├── 03_gold/03_views_handoff.sql
│   └── 04_quality/01_dq_checks.sql
└── tests/                    # Suite de pruebas estáticas y E2E del Data Warehouse
```

---

## 2. Prerrequisitos

- `git`
- Docker Desktop / Docker Engine con soporte `docker compose`
- Python 3.11

---

## 3. Configuración Inicial (`.env` y Entorno Virtual `.venv`)

1. Crea tu archivo `.env` a partir de la plantilla (`.env` está ignorado en `.gitignore`):

```bash
cp .env.example .env
```

Variables por defecto en `.env.example`:
- `POSTGRES_DB=olist_dw` / `PGDATABASE=olist_dw`
- `POSTGRES_USER=olist` / `PGUSER=olist`
- `POSTGRES_PASSWORD=olist_password` / `PGPASSWORD=olist_password`
- `PGHOST=localhost`, `PGPORT=5432`

Todos los scripts cargan `.env` mediante `load_dotenv(override=False)`, por lo que las variables definidas en el entorno del proceso siempre tienen prioridad.

2. Crea y activa el entorno virtual de Python 3.11 e instala las dependencias:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

> **Nota sobre `kaggle==2.2.5`:** En instalaciones limpias de Python 3.11, `six` suele instalarse de forma transitiva (`six==1.17.0`). Si algún entorno minimalista reportara `ModuleNotFoundError: No module named 'six'` al importar `kaggle`, ejecuta `pip install six`.

---

## 4. Levantar PostgreSQL 16 con Docker Compose

Inicia el contenedor `olist_postgres` (`postgres:16-alpine`, base de datos `olist_dw`, puerto `${PGPORT:-5432}:5432`, volumen persistente `olist_pgdata` y healthcheck `pg_isready`):

```bash
docker compose up -d
docker compose ps
```

Verifica que el estado aparezca como `healthy` antes de ejecutar los scripts.

---

## 5. Descarga de Datos (`scripts/download_olist.py`) y Respaldo Manual

### Opción A — Descarga automática con API de Kaggle

`scripts/download_olist.py` soporta los **4 métodos oficiales de autenticación** de Kaggle:

1. Archivo `~/.kaggle/kaggle.json` (o `$KAGGLE_CONFIG_DIR/kaggle.json`) con permisos `chmod 600 ~/.kaggle/kaggle.json`.
2. Archivo `~/.kaggle/access_token` (o `access_token.txt`).
3. Variable de entorno `KAGGLE_API_TOKEN`.
4. Variables de entorno `KAGGLE_USERNAME` y `KAGGLE_KEY`.

Ejecuta la descarga hacia `data/raw/`:

```bash
.venv/bin/python scripts/download_olist.py
```

Opciones útiles: `--skip-existing`, `--force`, `--verify-only`, `--raw-dir <ruta>`.

### Opción B — Respaldo Manual (sin API de Kaggle)

Si no cuentas con credenciales de API de Kaggle, realiza la descarga manual:

1. Descarga el archivo ZIP del dataset **`olistbr/brazilian-ecommerce`** desde Kaggle (`https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce`).
2. Descomprime los CSV dentro de `data/raw/`.
3. El archivo de Kaggle contiene 9 CSVs; el Data Warehouse requiere y valida exactamente estos **6 archivos CSV**:
   - `data/raw/olist_orders_dataset.csv`
   - `data/raw/olist_order_items_dataset.csv`
   - `data/raw/olist_products_dataset.csv`
   - `data/raw/olist_sellers_dataset.csv`
   - `data/raw/olist_customers_dataset.csv`
   - `data/raw/product_category_name_translation.csv`
4. Verifica la integridad y existencia de los 6 archivos requeridos sin llamar a la API:

```bash
.venv/bin/python scripts/download_olist.py --verify-only
```

---

## 6. Ejecución del Pipeline End-to-End y Validación de Calidad (DQ)

Ejecuta el pipeline completo (`00_init` → `01_bronze` DDL + `load_bronze_tables` → `02_silver` DDL/carga → `03_gold` DDL/carga/vistas → `04_quality` DQ checks):

```bash
.venv/bin/python scripts/run_pipeline.py
```

Banderas disponibles:
- `--raw-dir <ruta>`: sobreescribe `DATA_RAW_DIR` / `data/raw`.
- `--skip-dq`: omite `sql/04_quality/01_dq_checks.sql` al final.

### Ejecución independiente de DQ checks con `psql`

Para correr únicamente `sql/04_quality/01_dq_checks.sql` deteniendo ante cualquier `RAISE EXCEPTION`:

```bash
docker compose exec -T postgres psql -U olist -d olist_dw -v ON_ERROR_STOP=1 -f - < sql/04_quality/01_dq_checks.sql
```

O con un cliente `psql` local:

```bash
PGPASSWORD=olist_password psql -h localhost -p 5432 -U olist -d olist_dw -v ON_ERROR_STOP=1 -f sql/04_quality/01_dq_checks.sql
```

Para consultar la conciliación exacta (`status = 'OK'` y diferencia `0.00`) y el resumen mensual de exclusiones/retrasos tras correr el pipeline:

```bash
docker compose exec -T postgres psql -U olist -d olist_dw -c "SELECT * FROM gold.vw_layer_reconciliation;"
docker compose exec -T postgres psql -U olist -d olist_dw -c "SELECT * FROM gold.vw_monthly_delay_audit;"
```

---

## 7. Exportación de Snapshots Gold (`scripts/export_gold_handoff.py`)

Exporta las 3 vistas de Gold y el log de ingesta Bronze a formato **Parquet** y **CSV** en `data/exports/`, verificando paridad de filas, columnas y tipos numéricos en lectura de vuelta (`pyarrow.parquet` y `pandas.read_csv`):

```bash
.venv/bin/python scripts/export_gold_handoff.py
```

Banderas disponibles:
- `--exports-dir <ruta>`: sobreescribe `DATA_EXPORTS_DIR` / `data/exports`.

Archivos generados en `data/exports/` (`.parquet` y `.csv` para cada uno):
1. `vw_orders_modeling_base` (`vw_orders_modeling_base.parquet`, `vw_orders_modeling_base.csv`)
2. `vw_monthly_delay_audit` (`vw_monthly_delay_audit.parquet`, `vw_monthly_delay_audit.csv`)
3. `vw_layer_reconciliation` (`vw_layer_reconciliation.parquet`, `vw_layer_reconciliation.csv`)
4. `bronze_ingestion_log` (`bronze_ingestion_log.parquet`, `bronze_ingestion_log.csv`)

---

## 8. Guía de Handoff para el Equipo 10 (Modelado y EDA/Simulación)

Consulta el detalle completo de columnas, reglas de exclusión y contrato de no-leakage en `docs/data_dictionary.md`.

- **Para Modelado (`vw_orders_modeling_base.parquet`):**
  - Carga directa con Python/Pandas:
    ```python
    import pandas as pd
    df = pd.read_parquet("data/exports/vw_orders_modeling_base.parquet")
    ```
  - **Partición temporal:** Usa meses completos de `approval_year_month` (~60 % entrenamiento / ~20 % validación / ~20 % prueba).
  - **Contrato Point-in-Time (PIT) y No-Leakage:** `order_delivered_customer_date` se incluye **únicamente** como corte temporal (*cutoff*) para calcular historial de retrasos por vendedor/ruta solo con pedidos ya entregados antes de aprobar el pedido actual (`hist.order_delivered_customer_date < curr.order_approved_at`). Nunca la uses como predictor del pedido actual. Las columnas post-aprobación/auditoría (`order_delivered_carrier_date`, `has_carrier_date_anomaly`, `order_status`, `is_evaluable`, `exclusion_reason`) fueron excluidas de esta vista.
  - **Línea base y evaluación:** Comparar Regresión Logística y Árbol de Decisión de profundidad limitada frente al baseline por `promised_days_from_approval` ascendente.

- **Para EDA y Simulación (`vw_monthly_delay_audit`, `vw_layer_reconciliation`, `bronze_ingestion_log`):**
  - Audita la conciliación exacta (`0.00`) entre capas con `vw_layer_reconciliation` y las exclusiones mensuales/tasa de retraso con `vw_monthly_delay_audit`.
  - Para la simulación de capacidad diaria de revisión al **10 %** sobre `vw_orders_modeling_base`, ordena las puntuaciones de riesgo con desempate determinista por `order_id ASC` y mide *recall* y *precision* de pedidos tardíos (`is_late = 1`).

- **Disciplina Git:** `.gitignore` protege `.env`, `.venv/` y `data/raw/*.csv` para no versionar credenciales ni archivos crudos pesados. Verifica con `git status` antes de cualquier commit.

---

## 9. Reproducción Completa (Modelado, Notebooks y Artículo)

Los snapshots de Gold ya están versionados en `data/exports/`, por lo que puedes reproducir la etapa analítica directamente sin levantar Docker (o después de correr las secciones 4–7):

1. **Predictores PIT y experimentos base de modelado (`docs/modeling.md`):**
   ```bash
   .venv/bin/python scripts/build_features.py --check
   .venv/bin/python scripts/train_models.py
   ```
   *(Opcional para los experimentos complementarios: `scripts/train_extra_models.py`, `scripts/train_advanced_models.py` y `scripts/quota_sensitivity.py`.)*

2. **Notebooks CRISP-DM oficiales del artículo (ejecutar en este orden):**
   - Primero ejecuta `notebooks/01_exploracion_y_preparacion.ipynb` (genera `data/features/orders_prepared_crisp.parquet`, que está en `.gitignore`, y las tablas/gráficas de `reports/eda/` y `reports/prep/`).
   - Después ejecuta `notebooks/02_modelado_evaluacion_y_explicabilidad.ipynb` (consume `data/features/orders_prepared_crisp.parquet` y genera `reports/modeling_crisp/` y `reports/eval_crisp/`).

3. **Compilación del artículo LaTeX:**
   ```bash
   cd article
   pdflatex articulo_olist_equipo10.tex
   bibtex articulo_olist_equipo10
   pdflatex articulo_olist_equipo10.tex
   pdflatex articulo_olist_equipo10.tex
   ```

4. **Suite de pruebas del Data Warehouse:**
   ```bash
   .venv/bin/python -m unittest discover -s tests -p "test_static_contracts.py" -v
   ```
   *(Con Docker activo, `.venv/bin/python -m unittest discover -s tests` corre la suite E2E completa contra PostgreSQL 16.)*
