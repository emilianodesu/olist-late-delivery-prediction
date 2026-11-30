# Modelado predictivo y experimentación (Equipo 10)

Responsable: Fabián Rueda Reyes.

> **Nota sobre la selección final.** Este documento registra el experimento base con partición fija
> (validación mar–may 2018, prueba jun–ago 2018) y los análisis adicionales que lo acompañaron.
> La selección final del modelo se hizo después con validación temporal de 7 cortes mensuales,
> sobre los mismos predictores point-in-time y algunas variables nuevas, y está en
> *notebooks/02_modelado_evaluacion_y_explicabilidad.ipynb* y en el artículo
> (*article/articulo_olist_equipo10.pdf*). Por eso algunas cifras difieren: por ejemplo, la logística
> sin historial obtiene aquí 25.8 % de cobertura en prueba y en el artículo 14.9 %, porque cambian el
> protocolo de selección y la regularización. Las cifras oficiales del proyecto son las del artículo.
Entrada: *data/exports/vw_orders_modeling_base.parquet* (handoff de Gold).

## 1. Cómo reproducir

```bash
python scripts/build_features.py --check   # ~10 s: historial PIT + partición
python scripts/train_models.py             # ~1 min: modelos, puntuaciones y métricas
```

Ambos scripts son deterministas: dos corridas dan exactamente las mismas métricas y puntuaciones.

| Salida | Contenido |
|---|---|
| *data/features/orders_features.parquet* | pedidos + historial PIT + columna *split* (se regenera, no se versiona) |
| *data/scores/risk_scores.parquet* | puntuaciones por pedido para la simulación de Isaac |
| *reports/modeling/* | selección en validación, métricas, coeficientes y reglas de los árboles |

## 2. Partición temporal

Usamos meses completos de *approval_year_month*.

| Split | Meses | Pedidos | Tasa de retraso |
|---|---|---|---|
| history_only | 2016 | 267 | 1.1 % |
| train | 2017-01 a 2018-02 | 56,870 (59 %) | 6.6 % |
| val | 2018-03 a 2018-05 | 20,647 (21 %) | 10.3 % |
| test | 2018-06 a 2018-08 | 18,610 (19 %) | 3.6 % |

Los pedidos de 2016 solo aportan historial; no se entrenan ni se evalúan.

## 3. Predictores point-in-time (*build_features.py*)

Para un pedido aprobado en T, el historial solo usa pedidos con entrega real antes de T.
Lo calculamos con una línea de tiempo de eventos (aprobaciones y entregas) y sumas acumuladas.
Con *--check* lo verificamos por fuerza bruta en 300 pedidos al azar.

Calculamos:

- Tasa de retraso por vendedor, estado destino y ruta, con suavizado m = 20
  (ruta → estado → global; vendedor → global).
- Duración típica de entrega (días de aprobación a entrega) por ruta y vendedor.
- Margen de la promesa: *promised_days_from_approval* menos la duración típica.
  Un margen bajo indica una promesa apretada.
- Indicadores de historial ausente y las mismas medidas con ventana de 90 días (sufijo *_w90*).

## 4. Entrenamiento (*train_models.py*)

- Modelos: regresión logística y árbol de decisión de profundidad 3 a 6.
- Referencia: regla base, que prioriza el menor plazo prometido.
- Variantes de predictores: *sin_historial*, *historial* e *historial_w90*.
- Preprocesamiento ajustado solo con entrenamiento: log1p y escalado de numéricas,
  one-hot de categóricas (categorías con menos de 30 pedidos se agrupan).
- Selección de hiperparámetros en validación con la métrica del proyecto:
  cobertura al revisar el 10 % superior de cada día (redondeo hacia arriba, empates por *order_id*).

Regla de etiquetas conocidas: para puntuar un periodo que empieza en S,
el modelo solo se entrena con pedidos entregados antes de S.
Para validación usamos 53,351 pedidos de train.
Para prueba reentrenamos con 75,121 pedidos de train + val y los hiperparámetros elegidos.

No usamos como predictores las tasas globales ni los conteos acumulados.
Cambian con el calendario y el modelo los usaba como un reloj; empeoraban validación.

## 5. Resultados (revisión del 10 % diario)

| Modelo | Cobertura val | Precisión val | Cobertura test | Precisión test |
|---|---|---|---|---|
| regla_base | 4.0 % | 4.0 % | 26.4 % | 9.3 % |
| logit_sin_historial | 25.4 % | 25.6 % | 25.8 % | 9.1 % |
| logit | 27.4 % | 27.6 % | 17.0 % | 6.0 % |
| logit_w90 | 27.0 % | 27.2 % | 16.7 % | 5.9 % |
| arbol_sin_historial | 23.1 % | 23.3 % | 12.2 % | 4.3 % |
| arbol | 21.3 % | 21.5 % | 11.3 % | 4.0 % |
| arbol_w90 | 17.6 % | 17.7 % | 13.3 % | 4.7 % |

Cobertura por mes en prueba:

| Mes | regla_base | logit_sin_historial | logit |
|---|---|---|---|
| 2018-06 | 12.7 % | 43.7 % | 39.4 % |
| 2018-07 | 15.0 % | 21.2 % | 23.3 % |
| 2018-08 | 34.2 % | 24.9 % | 10.1 % |

## 6. Lectura

- En validación, la regresión logística detecta 6 a 7 veces más retrasos que la regla base.
  El historial suma unos 40 retrasos detectados (539 → 581).
- En prueba, la regla base gana en el agregado por agosto de 2018.
  En ese periodo Olist recortó sus plazos: el plazo promedio pasó de 28.1 días en junio a 19.9 en julio y 15.4 en agosto
  (entre enero y mayo se mantuvo entre 22 y 27).
  Con promesas tan cortas, el plazo solo ya separa muy bien los pedidos tardíos.
- En junio y julio los modelos sí superan a la regla base.
- El historial no generaliza a prueba. La geografía del riesgo cambió:
  el Nordeste pasó de 23 % de retrasos en validación a 4.7 % en prueba.
- La hipótesis de la propuesta se cumple en validación y en parte del periodo de prueba,
  pero no de forma estable. Lo reportamos así, como prevé la propuesta.

## 7. Notas de honestidad metodológica

Durante el desarrollo revisamos métricas de prueba para diagnosticar el cambio de política de plazos.
Dos decisiones surgieron de ese diagnóstico: agregar el margen de la promesa
y quitar los predictores tipo reloj (esta última también mejoró validación).
Lo declaramos en el informe; los hiperparámetros sí se eligieron solo con validación.

## 8. Análisis adicional: más familias de modelos (*train_extra_models.py*)

Probamos más modelos con el mismo protocolo: mismos predictores y etiquetas conocidas,
hiperparámetros elegidos en validación y prueba una sola vez.
Corre en unos 17 minutos (AdaBoost es el más lento).

ID3 lo aproximamos con un árbol de criterio de entropía; scikit-learn solo hace cortes binarios.
El CART del análisis adicional reproduce exactamente al *arbol* principal, lo que sirve de control.

| Modelo | Variante | Cobertura val | Cobertura test | AUC val | AUC test |
|---|---|---|---|---|---|
| Regresión logística | con historial | 27.4 % | 17.0 % | 0.736 | 0.627 |
| Random forest | con historial | 27.2 % | 15.1 % | 0.632 | 0.571 |
| AdaBoost | con historial | 26.4 % | 14.8 % | 0.670 | 0.507 |
| Extra trees | con historial | 25.5 % | 11.9 % | 0.666 | 0.506 |
| Regresión logística | sin historial | 25.4 % | 25.8 % | 0.702 | 0.733 |
| AdaBoost | sin historial | 25.1 % | 15.2 % | 0.668 | 0.561 |
| Random forest | sin historial | 25.1 % | 13.6 % | 0.670 | 0.496 |
| Gradient boosting | sin historial | 24.3 % | 15.8 % | 0.678 | 0.626 |
| Bagging | sin historial | 23.9 % | 13.4 % | 0.637 | 0.579 |
| ID3 (entropía) | sin historial | 23.2 % | 12.2 % | 0.619 | 0.531 |
| CART | sin historial | 23.1 % | 12.2 % | 0.616 | 0.526 |
| Gradient boosting | con historial | 19.1 % | 14.8 % | 0.621 | 0.681 |
| Bagging | con historial | 14.2 % | 13.0 % | 0.489 | 0.676 |
| Regla base | — | 4.0 % | 26.4 % | 0.510 | 0.746 |

Ningún ensamble supera a la regresión logística, ni en validación ni en prueba.
Los modelos de árboles aprenden interacciones más finas (por ejemplo, región × categoría),
y justo esas relaciones cambiaron en 2018; la logística regularizada es más estable.
La conclusión principal no cambia: el límite está en el cambio de condiciones, no en la familia de modelo.

## 9. Análisis adicional II: boosting potente, reentrenamiento mensual y combinación (*train_advanced_models.py*)

Corre en unos 12 minutos (CatBoost es el más lento). Requiere *catboost* y *lightgbm*.

- CatBoost usa vendedor y ruta como categóricas nativas, con codificación ordenada.
- LightGBM usa la ruta como categórica (no el vendedor: demasiados niveles).
- Reentrenamiento mensual: al inicio de cada mes reentrenamos con todo lo entregado antes del día 1.
  Los hiperparámetros se eligen con entrenamiento fijo en validación y se reutilizan.
- Combinación: promedio ponderado del percentil de la logística y de la regla base, peso elegido en validación.

| Modelo | Cobertura val | Cobertura test |
|---|---|---|
| Logística con historial (principal) | 27.4 % | 17.0 % |
| Logística mensual con historial | 26.4 % | 18.2 % |
| Logística mensual sin historial | 25.6 % | 27.5 % |
| Logística sin historial (principal) | 25.4 % | 25.8 % |
| CatBoost sin historial | 24.7 % | 25.4 % |
| LightGBM sin historial | 23.6 % | 14.9 % |
| CatBoost con historial | 19.2 % | 22.5 % |
| Regla base | 4.0 % | 26.4 % |

- La combinación eligió peso 1 para el modelo: en validación la regla base no aporta nada,
  así que la combinación es igual a la logística sola.
- La logística mensual sin historial es el único modelo que supera a la regla base en prueba
  (27.5 % contra 26.4 %), aunque por poco. En agosto sube de 24.9 % a 27.1 %, todavía debajo de la regla base (34.2 %).
- CatBoost sin historial es el ensamble más estable entre validación y prueba, sin superar a la logística.
- Siguiendo estrictamente el protocolo, el modelo elegido sigue siendo la logística con historial,
  porque es la mejor en validación. Las variantes sin historial generalizan mejor a prueba.

## 10. Análisis adicional III: condiciones recientes

Agregamos tres variables PIT en *build_features.py* (verificadas por fuerza bruta con *--check*):

- Carga pendiente del vendedor: pedidos suyos aprobados antes de T y aún no entregados en T,
  en número y relativa a sus aprobaciones de los últimos 30 días.
- Retrasos de los últimos 14 días hacia el estado destino (suavizados hacia la tasa global de 14 días).
- Volumen relativo: aprobaciones de los últimos 7 días contra el promedio semanal de los últimos 28.

La tasa global de 14 días no entra como predictor: en validación ordena al revés (AUC 0.38),
igual que las tasas globales acumuladas.

Se corre con:

```bash
python scripts/train_advanced_models.py --algos logit catboost \
  --variants sin_historial reciente historial historial_reciente --tag reciente
```

| Modelo | Cobertura val | Cobertura test | AUC test |
|---|---|---|---|
| Logística con historial | 27.4 % | 17.0 % | 0.626 |
| Logística con historial + recientes | 26.9 % | 16.0 % | 0.661 |
| Logística + recientes | 25.6 % | 25.7 % | 0.751 |
| Logística sin historial | 25.4 % | 25.8 % | 0.733 |
| Logística mensual + recientes | 24.8 % | 26.7 % | 0.756 |
| CatBoost sin historial | 24.7 % | 25.4 % | 0.684 |
| CatBoost + recientes | 23.4 % | 29.1 % | 0.695 |
| Regla base | 4.0 % | 26.4 % | 0.746 |

- Con la logística, las variables recientes casi no cambian la cobertura,
  pero suben el AUC de prueba de 0.733 a 0.751: ordenan mejor la lista completa.
- CatBoost + recientes obtiene la mejor cobertura de prueba de todo el proyecto (29.1 %)
  y supera a la regla base en junio y julio (26.8 % y 28.5 % contra 12.7 % y 15.0 %),
  aunque no en agosto (29.8 % contra 34.2 %).
  Pero en validación queda debajo de otras opciones (23.4 %), así que el protocolo no lo elegiría.
  Lo reportamos como observación, no como resultado seleccionado.
