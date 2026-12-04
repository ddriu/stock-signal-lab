# Cierre del 3 de diciembre: aislamiento del correo de Stock y Arena

Base publicada: `e7b3c2a`. Todos los horarios citados son de Madrid.

- **Stock.** La [ejecución de madrugada](https://github.com/ddriu/stock-signal-lab/actions/runs/47241130592) no llegó a SMTP. Postgres rechazó `POST /daily_score_reports` con `P0001`: «El informe requiere la auditoría vigente del universo de Arena». Los dos reintentos de la mañana volvieron a encontrar el mismo código después de que Radar hubiese trabajado. No se debe pedir al usuario que vuelva a descargar su lista para resolver este rechazo.
- **Arena.** El [workflow](https://github.com/ddriu/stock-signal-lab/actions/workflows/arena-mail-recovery.yml) estaba activo, pero no registró un disparo nuevo con esa versión durante la revisión. No se conoce el motivo interno de GitHub. Se conservan sus propios horarios y se añade otro disparo cuando termina una ejecución **programada** y del propio repositorio de «Enviar alertas diarias», tanto si sale bien como si falla. Arena no lee sus resultados ni sus artefactos, valida su propio cierre y respeta la ventana de apertura y las reservas existentes.

## Contrato de almacenamiento

Los resúmenes de Stock van a `stock_close_reports`. Los informes aptos para Arena siguen en `daily_score_reports`, con el mismo trigger y la misma RPC de validación. El archivo combinado (solo servidor) conserva los enlaces de correo ya emitidos; Arena sigue consultando su tabla original. Las reservas existentes y nuevas comparten la misma clave `(owner, delivery_key)`. Cada reserva referencia exactamente un informe de su propietario y cierre. No se modifica la política verificada, el estado de las rondas, la cartera, las favoritas ni los destinatarios.

## Validación reproducible

| Entorno | Caso | Evidencia |
| --- | --- | --- |
| PostgreSQL WASM 0.5.8, datos sintéticos | Con la política `verified_only` el guardado antiguo reproduce `P0001`. Tras la migración se guarda Stock, se mantiene el informe de Arena y se sigue rechazando un informe de Arena sin auditoría. | `scripts/validate_arena_universe_policy_guard.mjs` |
| Mismo Postgres | Se conservan los informes y reservas anteriores. El segundo intento para la misma clave no reserva aunque cambie el origen del informe. Un envío incierto no se recicla. Se niega el acceso a roles de navegador y no se puede reservar un informe de otro propietario o cierre. | Misma prueba, con el SQL del archivo y las reservas, no una imitación en SQLite. |
| Transporte simulado | Stock entrega incluso con cero entradas si hay cobertura válida. Arena solo prepara antes de la apertura; después permite el estado fechado cuando procede. Si la aceptación no queda confirmada, no se reenvía automáticamente. | `tests/test_radar_close_circuit.py`, `tests/test_arena_digest.py`, `tests/test_arena_status_recovery.py`. |
| GitHub Actions | Reloj de Arena propio y respaldo sobre un evento de la rama principal del mismo repositorio; una ejecución manual/de prueba de Stock no activa el respaldo. | Pruebas de configuración y `actionlint` 1.7.12. La activación en el programador de GitHub queda pendiente de publicar. |

La suite completa pasó: 2.556 pruebas de Python. Pasaron también los ensayos de migraciones aisladas y los 18 casos sintéticos del servidor de correo de Arena de la copia local (sin conectar al sitio ni a SMTP).

## Publicación y comprobación (requiere aprobación)

1. Verificar que no se está ejecutando un correo y aplicar primero `20261204122128_stock_close_delivery_isolation.sql` en Supabase. Confirmar por lectura que existen la tabla, la vista y la RPC, y que sigue activo el trigger original de Arena. La migración no toca registros anteriores y falla sin aplicarse si no obtiene el bloqueo breve.
2. Publicar la rama en `main`. Confirmar ejecutor y versión de cada workflow por separado. El resumen de Stock debe usar el cierre correcto y su registro debe mostrar `sent` si Gmail aceptó el mensaje. Para Arena, comprobar el estado de preparación y la confirmación de Arena si procedía enviar. `pending_data`, `paused_data_quality` y un job verde no acreditan un envío.
3. Ante una reserva `reserved`, `uncertain` o una aceptación no confirmada, no forzar un segundo intento. Si ya pasó la apertura, no preparar decisiones para esa sesión. No disparar un envío real de prueba o una recuperación manual sin autorización.
