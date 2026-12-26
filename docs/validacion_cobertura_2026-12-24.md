# Cierre del 23 y mañana del 24 de diciembre de 2026

## Evidencia y límites

Los contadores de aquella mañana mostraban 95 análisis de 175 favoritas a
las 07:23 (Madrid). En el universo de Arena había 60 elegibles, 11 vetos de
calidad y 67 pendientes de 138 referencias estadounidenses. La cola podía
terminar con incidencias: no era una garantía de cobertura. El informe de
Arena ya había quedado fijado antes de que el [turno posterior del Radar](https://github.com/ddriu/stock-signal-lab/actions/runs/51534831735)
guardase 58 observaciones estadounidenses adicionales (54 completas y 4
parciales). Son observaciones, no 58 nuevas entradas ni necesariamente 58
empresas elegibles. La última revisión registró 155 precios, 149 análisis
completos, 4 parciales y 22 favoritas sin análisis. Quedaron 15 incidencias
de ajuste histórico sin verificar.

## Reproducción sin producción

La prueba usa símbolos sintéticos, horarios y recuentos equivalentes, no
las cotizaciones originales. No reabre una ronda, no accede al proveedor,
a modelos o a Gmail y no modifica las preferencias del usuario.

| Comprobación | Resultado esperado y observado |
| --- | --- |
| Arranque a las 07:23–07:24 | Sin fijar selección, decidir ni reservar mensajes. |
| Recuperación a las 08:23 | El informe posterior incorpora las 58 observaciones. Las ocho posiciones no favoritas y los dos mercados incompatibles no elevan la cobertura. |
| Stock 09:00 y Arena 09:15–09:30 | Con 153/173 y 125/138 evaluadas en la simulación, ambos esperan. Con 19/20 se abre cada turno a su hora. |
| 13:30, cobertura insuficiente | Dos resúmenes parciales distintos, con evidencias válidas. De las 125 evaluadas en Arena, el ejemplo permite 114 y mantiene 11 vetos. |
| Dos intentos de envío por canal | El transporte simulado recibe uno por canal. Una reserva no confirmada no permite repetir SMTP. |
| Falla una IA | Se conservan tres respuestas. Solo la cuarta se vuelve a consultar. Planificar no crea reserva de correo. |
| Cierre anticipado y Navidad | El día 24 se respeta el cierre de las 19:00 de Madrid. Para ese cierre, Stock corresponde al 25 y Arena a la apertura del lunes 28. Tras la apertura solo se permite estado. |

Pruebas: `tests/test_morning_review.py`, `tests/test_arena_data_cli.py`,
`tests/test_radar_close_recovery.py`, `tests/test_radar_chart_recovery.py`
y, en Arena, `tests/round-status.test.mjs` y `tests/quality-gate.test.mjs`.

## Verificación pendiente tras publicar

Desplegar primero el Worker que admite `plan` y después los horarios de
Stock. En la siguiente sesión, comprobar el avance guardado por mercado,
las cuatro respuestas sobre el mismo informe, una sola reserva por canal y
los registros de aceptación SMTP por separado. No repetir envíos inciertos.
No se ha medido cuántas de las 15 series reales recuperará la alternativa.
