# Análisis Exploratorio de Datos (EDA): Predicción temprana de entregas tardías en Olist

**Proyecto:** Minería de Datos — UNAM (IIMAS), Equipo 10  
**Notebook fuente:** `notebooks/01_exploracion_y_preparacion.ipynb`  
**Base de datos analizada:** Vistas consolidadas de la capa *Gold* exportadas en `data/exports/`.

---

## 1. Calidad de datos, conciliación entre capas y auditoría de exclusiones

### 1.1 Conciliación contable (*Bronze → Silver → Gold*)
La auditoría sobre `vw_layer_reconciliation` confirma integridad exacta en todo el flujo ETL: las 7 métricas verificadas reportan `status = 'OK'` y discrepancia `0.0` (`max_abs_diff = 0.0`).

- **Volúmenes preservados:** 99,441 pedidos (`order_count`) y 112,650 ítems (`order_item_count` y `delivery_item_count`).
- **Montos preservados:** 13,591,643.70 BRL en valor de mercancía y 2,251,909.54 BRL en flete.

### 1.2 Cobertura y cascada jerárquica de exclusiones (9 niveles)
Sobre el universo de 99,441 pedidos, 99,281 cuentan con fecha de aprobación (99.8391%) y **96,394 resultan evaluables (96.9359%)**, coincidiendo exactamente con `vw_orders_modeling_base` (`order_approved_at` del `2016-09-15 12:16:38` al `2018-08-29 15:10:26`, 23 meses distintos).

- **Exclusiones totales:** 3,047 pedidos (3.0641% del universo total); sobre pedidos aprobados representan 2,887 casos (2.9079%).
- **Principales motivos de exclusión:** `excl_not_delivered_status` (2,188; 71.8083% de excluidos), `excl_no_items` (629; 20.6433%), `excl_not_approved` (160; 5.2511%), `excl_impossible_seq_delivered_before_approved` (61; 2.0020%), `excl_missing_delivery_date` (8; 0.2626%), `excl_impossible_seq_estimated_before_approved` (1; 0.0328%), y 0 casos en `excl_missing_estimated_date` y `excl_impossible_seq_approved_before_purchase`.
- **Anomalías retenidas:** 1,313 `carrier_anomaly_orders` dentro de los evaluables, sin impacto en el objetivo definido al momento de aprobación.

### 1.3 Evolución mensual de exclusiones y completitud de la base modelable
- Entre meses con `>=10` pedidos aprobados, las mayores tasas de exclusión ocurren en `2016-10` (17.19%), `2017-02` (7.20%) y `2017-01` (5.92%); las menores en `2018-06` (1.14%), `2018-05` (1.78%) y `2018-08` (1.89%). El pico absoluto se da en `2017-11` (7,149 evaluables y 246 excluidos de 7,395 totales; 3.33%).
- `vw_orders_modeling_base` registra **0 nulos** en sus 30 columnas.
- **Balance global de `is_late`:** 89,862 entregas a tiempo (93.2236%) y **6,532 entregas tardías (6.7764%)**.

---

## 2. Exploración general de variables, distribuciones y correlaciones

### 2.1 Inventario y rol contractual de variables
Las 30 columnas se distribuyen en 6 roles: **2 identificadores** (`order_id`, `customer_id`; 96,394 únicos), **4 fechas/temporales**, **13 predictores numéricos**, **8 predictores categóricos/booleanos**, **1 corte PIT no predictor** (`order_delivered_customer_date`, excluida del modelado) y **2 variables objetivo** (`is_late`, `delay_days`).

### 2.2 Estadísticos descriptivos, asimetría y colas extremas
- **Plazo y aprobación:** `promised_days_from_approval` es moderadamente simétrica (mediana 23.0 días, media 23.8678, P99 = 50.0, máx = 154.0, sesgo = 0.8978); `approval_delay_hours` presenta fuerte sesgo positivo (mediana 0.34 h, media 10.1946, P99 = 89.0807, máx = 741.44, sesgo = 4.2781; 64.0496% aprobados en `<=1` hora).
- **Montos, peso y volumen:** alta asimetría positiva en `total_price` (mediana 86.60, P99 = 990.00, máx = 13,440.00, sesgo = 9.8862), `total_freight` (mediana 17.18, P99 = 104.2677, máx = 1,794.96, sesgo = 12.2758), `freight_ratio` (mediana 0.2244, P99 = 1.4591, máx = 21.4471, sesgo = 9.6706), `total_weight_g` (mediana 750.0 g, P99 = 22,350.0, máx = 184,400.0, sesgo = 6.5723) y `total_volume_cm3` (mediana 7,252.0, P99 = 135,805.74, máx = 1,476,000.0, sesgo = 7.3584).
- **Conteos:** 90.0118% de los pedidos tienen 1 ítem (`item_count == 1`) y 98.6794% un solo vendedor (`seller_count == 1`), con asimetrías entre 7.5583 y 14.1079.

### 2.3 Cardinalidad y concentración de variables categóricas
- **Geografía concentrada:** `customer_region` (5 niveles) agrupa 68.5987% en `SE`; `customer_state` (27) concentra 41.9476% en `SP` (77.1749% en Top 5); `primary_seller_state` (22) concentra 70.8758% en `SP` (94.5671% en Top 5).
- **Rutas, categoría y vendedor:** `route_state_pair` (429 rutas) concentra 31.7333% en `SP->SP` (54.7835% en Top 5); `primary_category_en` (72 categorías) tiene a `bed_bath_table` como líder con 9.5462% (39.4049% en Top 5); `primary_seller_id` (2,958 vendedores) está muy fragmentada (1.8653% en el #1; 8.1343% en Top 5).

### 2.4 Correlaciones de Spearman y colinealidad
- **Con `is_late`:** todas las correlaciones univariadas son bajas (`|r| <= 0.0523`), lideradas por `total_freight` (0.0523), `approval_delay_hours` (0.0315), `total_order_value` (0.0292), `seller_count` (-0.0265) y `promised_days_from_approval` (-0.0253).
- **Con `delay_days`:** asociación negativa marcada con `promised_days_from_approval` (`r = -0.5722`) y `total_freight` (`r = -0.1551`).
- **Colinealidad alta (`|r| >= 0.70`, 6 pares):** `total_price`–`total_order_value` (0.9898), `total_weight_g`–`max_item_weight_g` (0.9827), `total_price`–`freight_ratio` (-0.7847), `total_weight_g`–`total_volume_cm3` (0.7812), `max_item_weight_g`–`total_volume_cm3` (0.7579) y `total_order_value`–`freight_ratio` (-0.7063).

---

## 3. Serie temporal, estacionalidad y cambio de régimen en plazos

### 3.1 Particiones cronológicas oficiales (`split`)

| Partición | Periodo | Meses | Pedidos | % del total | Tardíos | Tasa de retraso (%) | Plazo prometido medio (días) | Plazo prometido mediano (días) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `history_only` | 2016-09 a 2016-12 | 3 | 267 | 0.2770% | 3 | 1.1236% | 55.0824 | 53.0 |
| `train` | 2017-01 a 2018-02 | 14 | 56,870 | 58.9974% | 3,739 | 6.5746% | 24.9979 | 24.0 |
| `val` | 2018-03 a 2018-05 | 3 | 20,647 | 21.4194% | 2,120 | 10.2678% | 22.9379 | 22.0 |
| `test` | 2018-06 a 2018-08 | 3 | 18,610 | 19.3062% | 670 | 3.6002% | 20.9985 | 20.0 |

### 3.2 Estacionalidad, cambio de régimen y distribución de `delay_days`
- **Picos de retraso (`pedidos >= 10`):** `2018-03` (`val`) con 19.2009% (1,360/7,083), `2018-02` (`train`) con 13.6211% (890/6,534) y `2017-11` (`train`) con 12.2255% (874/7,149). Mínimos: `2016-10` (0.7547%), `2018-06` (1.1651%) y `2017-07` (2.7959%).
- **Recorte de plazos en `test`:** `promised_days_from_approval` cae de 28.0589 días en media (mediana 28.0) en `2018-06` a 19.9150 en `2018-07` (-8.1439 días) y 15.3784 en `2018-08` (-4.5365 días; **-12.6805 días en media** y **-14.0000 en mediana** entre junio y agosto), acompañando el repunte de retrasos de 1.1651% a 3.2054% y 6.2510%.
- **Distribución de `delay_days`:** Global media -11.8753, mediana -12.0 (rango -147 a 188; 1,291 en 0 días); a tiempo media -13.5106, mediana -13.0; tardíos media 10.6225, mediana 7.0 (Q25 = 3.0, Q75 = 13.0, P90 = 22.0; 152 pedidos >45 días).

### 3.3 Comparación año contra año (ene–ago 2017 vs. ene–ago 2018)
- La tasa media de retraso en enero–agosto pasa de **3.4903% en 2017** a **7.7242% en 2018**, con correlación de Pearson de apenas **0.1509** entre ambos años.
- **Choque atípico feb–mar 2018:** febrero salta de 2.8083% a 13.6211% (+10.8128 pp) y marzo de 4.6220% a 19.2009% (+14.5789 pp), mientras que en 2017 el máximo del periodo había sido abril (6.5408%).
- **Divergencia estival de plazos:** en junio–agosto de 2017 el plazo medio rondó 23.5–24.2 días, mientras en 2018 pasó de 28.0589 (+3.8709 días vs. 2017) a 19.9150 (-3.6353) y 15.3784 (-8.1897).

---

## 4. Geografía, rutas y perfil del pedido frente al retraso

- **Macro-regiones IBGE y *drift*:** globalmente lideran `NE` (12.7198%, 1,150/9,041) y `N` (8.5746%, 154/1,796), frente a `CO` (6.5256%), `SE` (6.1187%) y `S` (5.9024%). Entre `val` y `test` ocurre una caída abrupta en todas las regiones, destacando `NE` (de 23.1153% en `val` y 11.7742% en `train` a **4.7416% en `test`**, -18.3737 pp vs. `val`) y `N` (de 23.9264% a 1.9934%, -21.9330 pp).
- **Envíos interestatales y rutas:** los envíos interestatales (64.1928% del volumen) registran 8.0335% de retraso frente a 4.5225% en envíos locales (+3.5110 pp; razón 1.7763). Entre las 49 rutas con `>=200` pedidos destacan por tasa `SP->AL` (23.9216%), `SP->MA` (19.0184%), `SP->SE` (16.4251%) y `SP->PI` (16.4134%), y por volumen `SP->RJ` (14.1802%, 1,152/8,124) y `SP->BA` (12.8962%, 297/2,303).
- **Perfil del pedido:** `promised_days_from_approval` muestra patrón no monótono (máximo en Q2 `(17, 22]` días con 8.2064%; mínimo en Q5 `>30` días con 4.8436%); `total_weight_g` crece de 6.0835% (Q1) a 7.5496% (Q5); `freight_ratio` varía levemente (6.4391%–7.0439%); y `is_multi_seller` contrasta 6.8534% en 1 vendedor frente a 1.0212% en multi-vendedor (13/1,273).
- **Categorías (`>=500` pedidos, 26 de 72):** mayores tasas en `baby` (8.1395%), `office_furniture` (8.0735%) y `electronics` (7.6739%); menores en `luggage_accessories` (4.2406%), `home_appliances` (4.4177%) y `small_appliances` (4.7934%).

---

## 5. Implicaciones para el modelado y la partición temporal

1. **Fragilidad del corte fijo `val` y justificación de *expanding-window CV*:** la partición `val` (`2018-03`–`2018-05`) concentra **64.15%** de sus retrasos en un solo mes atípico (`2018-03`: 1,360 de 2,120 tardíos; tasa 19.2009%), y la comparación 2017 vs. 2018 (`r = 0.1509`) confirma que no existe una estacionalidad anual repetible. Por ello, en el bloque de mejoras de modelado se empleará **validación temporal con ventana expansiva** (*expanding-window CV*) sobre el historial previo a `test`, manteniendo **intacto** `test` (`2018-06`–`2018-08`).
2. **Cambio de régimen en plazos y *drift* regional en `test`:** el recorte de -12.6805 días en `promised_days_from_approval` entre junio y agosto de 2018 y la caída del Nordeste en `test` (4.7416% vs. 23.1153% en `val`) introducen *covariate shift* y *prior shift*, exigiendo regularización de variables de alta cardinalidad, calibración probabilística y evaluación mensualizada en `test`.
3. **Colinealidad, colas pesadas y no linealidad:** las correlaciones univariadas con `is_late` son bajas (`|r| <= 0.0523`), existen 6 pares de predictores con `|r| >= 0.70` y fuerte asimetría en montos/pesos, lo cual favorece modelos basados en árboles (*gradient boosting*) junto con ingeniería de variables históricas/geográficas suavizadas y métricas sensibles al desbalance de 6.7764% (PR-AUC y *recall* operativo).

---

## 6. Inventario de artefactos generados

| Artefacto | Descripción |
| :--- | :--- |
| `reports/eda/tabla_exclusiones.csv` | Desglose ordenado de los 8 motivos jerárquicos de exclusión |
| `reports/eda/tabla_inventario_variables.csv` | Inventario de las 30 columnas por rol contractual, tipo y cardinalidad |
| `reports/eda/tabla_descriptivos_numericas.csv` | Estadísticos descriptivos y sesgo de los 13 predictores numéricos |
| `reports/eda/tabla_correlaciones_spearman.csv` | Matriz de correlaciones de Spearman entre predictores numéricos y objetivos |
| `reports/eda/tabla_mensual_retrasos_plazos.csv` | Serie mensual de pedidos, retrasos, plazos prometidos y `delay_days` |
| `reports/eda/tabla_retrasos_region_split.csv` | Volumen y tasa de retraso por macro-región IBGE global y por `split` |
| `reports/eda/tabla_top_rutas_riesgo.csv` | Top 10 rutas `route_state_pair` con mayor tasa de retraso (`>=200` pedidos) |
| `reports/eda/tabla_perfil_pedido.csv` | Tasa de retraso por quintiles de plazo, flete, peso y `is_multi_seller` |
| `reports/eda/01_exclusiones_mensuales.png` | Evolución mensual de pedidos evaluables vs. excluidos y tasa de exclusión |
| `reports/eda/02_serie_temporal_retrasos.png` | Serie mensual de volumen y tasa de retraso con particiones temporales |
| `reports/eda/03_evolucion_plazos_prometidos.png` | Evolución mensual de `promised_days_from_approval` (media, mediana, Q25–Q75) |
| `reports/eda/04_distribucion_delay_days.png` | Distribución global y condicional (`is_late = 1`) de `delay_days` |
| `reports/eda/05_retrasos_por_region_split.png` | Tasa de retraso por macro-región IBGE en `train`, `val` y `test` |
| `reports/eda/06_perfil_pedido_vs_retraso.png` | Panel 2×2 del perfil del pedido frente a la tasa de retraso |
| `reports/eda/07_distribuciones_numericas.png` | Distribuciones truncadas al P99 de las 6 variables continuas principales |
| `reports/eda/08_matriz_correlaciones.png` | Mapa de calor de correlaciones de Spearman |
| `reports/eda/09_comparacion_anual_2017_2018.png` | Comparación mes a mes (ene–ago 2017 vs. 2018) de tasa de retraso y plazo medio |
