# Radar, Stock Signal Lab y Arena · validación del 3 de diciembre de 2026

Rama local: `codex/radar-automatic-circuit-20261203`. Base: `a6c2b19895879`.
No se ha publicado, ejecutado ninguna ronda, enviado correo real ni modificado
cartera, favoritas, historial, destinatarios o configuración de Arena.

## Qué fallaba

- En la revisión manual observada de 178 referencias, el primer bloque aún no
  estaba confirmado tras 206 segundos. La ruta anterior esperaba, en serie, a
  histórico, fundamentales y referencias antes de guardar el bloque. Esa
  observación no mide por separado la latencia de cada proveedor.
- El [fallo del 2 de diciembre](https://github.com/ddriu/stock-signal-lab/actions/runs/46977142834)
  se ejecutó a las 22:42 de Madrid (21:42 UTC), fuera de la antigua ventana
  23:00–06:00, aunque ya había pasado el margen del cierre de Nueva York.
  El registro muestra `archivo=blocked` y un `ValueError` al recuperar
  el correo. Una prueba con un archivo bloqueado y sin observaciones de ese
  cierre reproduce el fallo y comprueba que ahora queda pendiente sin reserva.
  «Bloqueado» es un estado de autorización de Arena, no una prueba de que cada
  precio de la lista falte.
- Una consulta limitada a Yahoo devolvió una fila incompleta en el último cierre
  esperado de SPY. El camino de ajuste rechazaba toda la serie antes de
  comprobar si esa fila correspondía a una sesión exigible. Ahora una fila
  aún no publicada no puede servir de cierre ni invalida el cierre previo
  durante el margen de publicación. Un histórico inválido sigue bloqueado.
- La prueba de navegador verificó la lectura, no solo el guardado: una fecha
  de registro SQLite sin zona horaria podía parecer futura en un servidor con
  hora de Madrid. Los nuevos análisis registran UTC explícito; no se ha
  reescrito ningún registro anterior.

## Comportamiento al desplegar

| Tarea | Comportamiento |
|---|---|
| Radar → Resumen | Revisión automática de favoritas privadas y posiciones, por cierre oficial de cada mercado, con 20 minutos de margen. No depende de una sesión web abierta. «Actualizar precios» no consulta fundamentales; «Actualizar análisis» reutiliza los cierres vigentes. |
| Reanudar | Punto de guardado por propietario y bloques de seis. Una incidencia del proveedor queda asociada al valor. En automático se vuelven a intentar incidencias recuperables después de una hora; los fundamentales parciales tienen su propio plazo. Un cierre confirmado que no cambia no se vuelve a descargar. |
| Pausar revisión | Frena la secuencia sin borrar los bloques confirmados. Un bloque que ya espera al proveedor puede tardar en liberar su reserva; el mismo cierre no se reanuda automáticamente tras la pausa. Puedes reanudar tú, o se abrirá otra revisión cuando se publique un nuevo cierre. |
| Radar → Entradas hoy | Técnico y crecimiento + momentum se presentan por separado. Largo plazo muestra calidad, valoración, riesgo y tesis, no «entrada fuerte». Se distinguen pendientes, cartera y entradas nuevas. La lectura conjunta sigue disponible aparte. |
| Correo de Stock Signal Lab | Cierre XNYS reciente, incluso con cero entradas si hay observaciones utilizables. Cada valor indica su propia fecha de cierre. No crea una sesión festiva. Si arranca fuera de la ventana normal, puede recuperar hasta el día natural siguiente y se etiqueta como entrega retrasada. Si no hay datos, queda pendiente sin reservar. No necesita autorización de Arena. |
| Correo de Arena | Usa solo el informe exacto que supera sus controles actuales de universo y datos. Planea antes de la apertura; después, solo puede solicitar un resumen de estado del cierre cuando procede. Si la apertura pasa durante la preparación, no remite ese plan como vigente. Un informe propio del correo de Stock no sustituye al de Arena. |
| Registro de correo | «Aceptado» significa aceptación SMTP, no recepción. Una reserva previa, un resultado incierto o un fallo de confirmación tras la aceptación no se liberan para intentar enviar otra copia. Los workflows tienen programaciones y estados independientes. |

Horarios: el Radar se programa cada hora en el minuto 37 UTC. Stock intenta
a las 22:53 y 23:00 de lunes a viernes y recupera a las 01:17, 07:49 y
10:49 de martes a sábado, en hora de Madrid. Arena tiene intentos propios a
las 23:41, 01:47, 07:35, 10:35 y 16:35 según el día de la semana. El reloj
real y el calendario bursátil prevalecen sobre el cron. GitHub puede
[retrasar ejecuciones programadas](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule);
estos horarios no son una garantía de ejecución ni de entrega.

## Pruebas

| Entorno | Caso | Resultado |
|---|---|---|
| Simulado · SQLite, fuentes inyectadas | 180 referencias de EE. UU., España y Reino Unido. Interrumpir tras el primer bloque y reanudar con otra instancia; incluir fallo de proveedor y mercado no compatible. | 180 resultados registrados; los seis iniciales no se repiten; 178 históricos válidos. Primer guardado 0,26 s / total 2,43 s en una ejecución local. |
| Simulado · transporte con latencias controladas | Etapas en serie anteriores frente a la actualización de solo precios paralela; 178 valores, sin medir el mercado ni la red de producción. | Primer bloque 0,225 s → 0,020 s; total 6,545 s → 0,566 s. Esta comparación incluye la separación de fundamentales; no es una previsión de latencia real. |
| Simulado · cálculo y almacenamiento reales | Ciclo sin navegador entre el cierre europeo y el de EE. UU.; proveedor lento y fallo de guardado; análisis parcial. | Se conserva el cierre europeo cuando cambia el de EE. UU.; los parciales no pasan a completos; demora de proveedor y guardado se distinguen. |
| Simulado · informes sellados | Una empresa fuerte solo en técnico, otra solo en crecimiento, otra sin verificación y otra en cartera. | Cada empresa aparece en su método y sección; la tesis no se presenta como entrada. |
| Simulado · SMTP y API de Arena inyectados | Stock con cero entradas; reenvío duplicado y fallo posterior a DATA; Arena antes/después de apertura y cambio de hora durante la preparación. | Stock genera un solo mensaje válido, incluso con el componente Arena indisponible. No se repite al faltar confirmación. Arena no envía como vigente un plan caducado. |
| Chrome real · sesión autenticada, datos sintéticos | Escritorio de 1.360 px y móvil de 390 px, actualización de 180 referencias, cerrar y abrir otra sesión, reanudar con teclado, consultar Entradas hoy y entrar con la cuenta QA2. | Primer bloque confirmado en 2,36 s; 34,69 s en total, incluido el cambio de sesión. El primer bloque no se repite; QA2 no ve la revisión de QA. Entradas hoy leyó seis análisis técnicos guardados. |
| Pausa · SQLite, fuentes simuladas | Pausar entre bloques y mientras hay un bloque reservado desde otra sesión. | La pausa no borra los bloques previos, el bloque interrumpido libera su reserva y el programador no reanuda el mismo cierre por su cuenta. |
| Yahoo · dos símbolos públicos, sin producción | Comprobación acotada de SPY y VOD.L para el cierre del 2 de diciembre. | La vía directa no acreditó el ajuste de los dos históricos. No se aceptaron como datos verificados ni se guardaron. No implica que todos los valores o todas las fuentes fallen. |

Reproducción: `python -m pytest -q`. Las pruebas del circuito se agrupan en
`tests/test_radar_close_circuit.py`, `tests/test_completed_price_validation_order.py`,
`tests/test_arena_data_cli.py` y `tests/test_arena_digest.py`. El fixture
`tests/browser_close_circuit_fixture.py` se ejecuta solo en localhost, con un
directorio nuevo indicado por `SSL_RADAR_BROWSER_QA_DIR`. El guion
`tests/browser_close_circuit.mjs` usa Playwright y Chromium/Chrome. No necesita
credenciales ni proveedores reales.

## Pendiente tras aprobación

Publicar, arrancar Streamlit en un proceso limpio y comprobar Radar y Entradas
hoy con sesión iniciada. Después verificar por separado el cierre que usó
cada workflow, su reserva y su aceptación SMTP. Si ya hay reserva incierta,
conciliarla antes de cualquier reenvío: no liberar ni duplicar reservas.
No se ha validado la programación, Supabase remoto ni la entrega de Gmail en
producción desde esta rama.
