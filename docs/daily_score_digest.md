# Puntuaciones diarias: una vista y un solo correo

La estrategia original y su configuración no cambian. El informe muestra la
salida observada de crecimiento + momentum y conserva los demás enfoques por
separado. Una nota baja para comprar no ordena vender una posición existente.

## Lectura

- Cartera primero; después favoritas y candidaturas.
- Cinco sesiones reales cerradas del mercado de cada ticker, con fechas.
- Un hueco es «sin dato», nunca una nota reconstruida o arrastrada.
- Los cambios de perfil, versión, fuente o base contable se distinguen de una
  pérdida de fuerza del precio. No se comparan como si fueran iguales.
- La periodicidad y antigüedad de las métricas se muestran sin retocar scores.
- Una nota es una regla del modelo, no una probabilidad de ganar.

## Señal y verificación, por separado

La tabla principal muestra la señal original del motor, la suficiencia de sus
datos y el siguiente paso. Una «Entrada fuerte» bloqueada sigue visible como
señal del motor con **datos pendientes / compra no confirmada**. No se convierte
en una candidata verificada, ni su falta de datos significa vender. Las fuertes
con datos suficientes tampoco son órdenes: quedan pendientes de precio, evento,
costes, peso y riesgo. Los contadores distinguen ambas situaciones.

El histórico de cinco sesiones se consulta en el detalle, sin repetir cinco
fechas en cada fila. El correo usa las mismas lecturas del informe, incluye el
número de señales fuertes pendientes y muestra hasta tres, incluso si los avisos
de posiciones ocupan el resumen. Las favoritas restantes están en un desplegable.

La recuperación de fundamentales consulta cuentas fechadas aunque la ficha del
proveedor ya contenga ratios. El valor recalculado y su periodo se sustituyen
juntos; nunca se asigna una fecha general a un ratio distinto. SEC conserva
prioridad, y el respaldo Yahoo queda identificado como **anual**, no trimestral.
No se inventa flujo de caja libre sin inversión de capital, ni se certifican
ratios con unidades o ejercicios incompatibles. Un dato imposible de recuperar
permanece pendiente. La caché incorpora la versión del método, y una revisión
manual vuelve a consultar los fundamentales junto con los precios.

El método de recuperación y los periodos por métrica se conservan en las nuevas
revisiones. Los informes archivados no se reescriben; un cambio de procedencia o
de cifras puede impedir comparar directamente la nota con la sesión anterior.
La vista de crecimiento comparte el control de datos del resumen y no habilita
un plan de entrada mientras falte verificarlo. No cambian los parámetros del
motor, sus etiquetas, umbrales ni reglas de salida.

## Versionado y privacidad

El informe exacto se guarda antes del correo. Su SHA-256 cubre todo el contenido,
incluidos los avisos. El enlace `?digest=<identificador>` abre esa versión, no
un cálculo posterior. El backend filtra siempre por el usuario autenticado.
Un identificador no concede acceso a los informes de otro propietario.

Las tablas nuevas tienen RLS y permisos exclusivamente del backend
`service_role`. No se publican informes privados en GitHub ni se guardan claves,
destinatarios o mensajes completos de error SMTP en las entregas.

## Supervisor de sesión

Supabase Cron controla las 10:45 y 14:30 de Madrid, de lunes a viernes
con sesión XNYS. Los trabajos `stock-arena-1045-madrid` y
`stock-arena-1430-madrid` usan UTC (cron.timezone = GMT): de las dos horas
candidatas por turno solo la que coincide con Europe/Madrid hace lecturas.
La clave (día, turno) de `supervisor_private.checks` impide duplicados.
En festivos no se crea fila ni aviso. El flujo de GitHub
`market-supervisor.yml` solo prueba las lecturas al publicar, sin reloj ni SMTP.

* Radar: cierres publicados de cada plaza y favoritas actuales del titular.
  Las no compatibles quedan fuera del denominador. A las 10:45 se distingue
  la espera normal de la falta total de evidencia. A las 14:30 se señala una
  cobertura verificada inferior al 95 %, aunque se haya enviado un parcial.
* Stock: una entrega confirmada del titular y del destinatario previsto,
  vinculada al informe del cierre XNYS anterior. El viernes se comprueba por
  su fecha de cierre, aunque su correo fuera el sábado.
* Arena: una planificación pendiente o liquidada, cuatro decisiones de
  participantes distintos anteriores a la apertura, informe autorizado
  y una aceptación de correo normal. Un resumen no sustituye al plan.
  Reservas inciertas no prueban aceptación; esta no acredita llegada al buzón.

Las lecturas de Arena pasan por el agregado privado `supervisor_arena_status`.
Dos trabajos independientes de Supabase Cron consultan
`supervisor_private.incident('10:45')` o su equivalente para `14:30`
tres minutos después del turno. Devuelve NULL si no se debe avisar; si faltó
el registro en un día de mercado devuelve NO_CHECK tras dos minutos.
Solo las incidencias se notifican por Resend al destinatario habilitado de
Stock. No se ejecutan recogidas, rondas ni reenvíos desde este flujo.

La extensión http reside en `extensions`; el emisor solo en `supervisor_private`. Guardar únicamente
en Supabase Vault `stock_supervisor_resend_key` (clave de solo envío de Resend) y
`stock_supervisor_from` (dirección remitente autorizada, sin nombre). No copiar
claves en SQL, logs ni GitHub. Cada turno reserva una sola notificación y emplea
una clave de idempotencia. Sin configuración no envía y deja `unconfigured`.
Un estado `accepted` solo indica que Resend devolvió un identificador;
`failed` o `uncertain` no se reintentan. El canal no depende de GitHub, del Mac
ni de Gmail, pero requiere Supabase Cron y Resend operativos.

Para auditar desde el SQL Editor como administrador, sin activar ningún proceso:

```sql
select market_day, slot, observed_at at time zone 'Europe/Madrid' as madrid, result
from supervisor_private.checks order by observed_at desc limit 10;

select market_day, slot, status, http_status from supervisor_private.notices
order by attempted_at desc limit 10;
```

Calendario versionado: `python -m scripts.supervisor_calendar` genera el bloque
de sesiones y reglas de símbolo para una base vacía. XNYS llega a 2035;
XSES y XSHG solo a 2026 con la versión fijada de exchange-calendars.
Ante cambios de calendario o símbolos, revisar y actualizar con una migración
incremental, sin borrar comprobaciones ni volver a ejecutar la inicial.
La falta de cobertura se marca CALENDAR. Probar sin red con
`node scripts/test_supervisor_cron.mjs` (PGlite 0.5.8).

## Horario y entrega

Horas objetivo en Madrid. El Radar consulta cada mercado según su calendario
y margen de publicación. Tiene turnos a las 22:30 de lunes a viernes y a las
08:30 de lunes a sábado, además de revisiones horarias y refuerzos nocturnos.
Stock comprueba el cierre XNYS desde las 09:00 del día civil siguiente (sábado
para el viernes), con recuperaciones a las 10:15, 12:15, 13:30, 13:47, 14:17
y 16:17. El Radar programado en `main` activa directamente a Stock y a Arena
por separado al terminar, sin adelantar sus ventanas. Arena también escucha
el fin de Stock programado. Se ignoran las activaciones encadenadas, manuales
o de otros repositorios como origen de estos avisos; no se leen sus artefactos.
GitHub puede retrasar u omitir arranques. Un intento no implica aceptación de SMTP.

Si una revisión queda a medias, el Radar la reanuda desde el último bloque
guardado. Los fallos recuperables vuelven a la cola en otro turno al cumplirse
15 minutos desde el fallo de cada valor (en registros antiguos, desde el
inicio de la revisión). No se repite un símbolo dentro del mismo turno.
Los nuevos cierres tienen prioridad. Los análisis completos de la misma sesión
se conservan; los fundamentales parciales esperan cuatro horas desde la
observación de cada valor, salvo que la caché reciba antes datos completos.
Si falta un ajuste histórico, se permite una consulta alternativa de Yahoo
Chart con siete días más al inicio y el mismo fin. No es una segunda fuente
independiente. La respuesta debe cubrir el intervalo solicitado, coincidir
con los datos ya publicados y superar las comprobaciones de identidad,
moneda, histórico y sesión. No se empalman series.

En los arranques por horario de cada correo en `main`, antes de preparar el
informe, se dedica un máximo de seis minutos al Radar (ocho de límite del
paso), dejando al menos diez minutos de margen previsto antes de la apertura
de EE. UU. Se respeta una revisión activa y se omite la recuperación si Stock
ya tiene reserva o Arena ya tiene informe autorizado, según el canal. Este
paso no envía correo ni llama a modelos. Si falla, cada canal sigue aplicando
sus propios controles sobre los datos guardados. Las ejecuciones manuales y
las encadenadas mediante `workflow_run` no repiten este paso.

Antes de las 13:30 Stock exige que al menos el 95 % de favoritas compatibles
tenga un cierre validado y al menos un método verificado. Una posición que
no es favorita no eleva la cobertura. Cada método mantiene su propio filtro.
Desde las 13:30 se admite un resumen parcial explícito con evidencia válida.
Una cola vacía no prueba que todos los análisis estén disponibles.
Radar distingue los análisis completos, parciales y sin datos y señala las
incidencias sin bloquear los canales. Los registros de Radar y Stock separan
el ámbito principal de los adicionales sin mostrar destinatarios. Si tras
el corte Stock sigue pendiente por falta de datos o Arena no puede autorizar
el informe, el paso indica error sin forzar ni reservar el envío.
La fotografía de posiciones vigente se concilia por cuenta con movimientos
posteriores, sin añadir compras anteriores omitidas en esa fotografía.

Arena sigue la próxima apertura XNYS, incluso tras festivos. Desde las 09:15
puede preparar sin reservar correo; desde las 09:30 puede hacerlo y enviar.
Otros turnos: 10:35, 12:35, 13:30, 13:53, 14:23 y 16:35.
Hasta las 13:30 se exige el 95 % de su universo evaluado. El veto de calidad
cuenta como revisado, no como elegible. Las pendientes de la política
«solo verificados» sí cuentan en el denominador, las plazas ajenas no.
La cobertura parcial nunca sustituye la autorización del informe. Se
conservan el informe común y las decisiones válidas. Tras la apertura solo cabe un estado
identificado como tal; no se crean decisiones retroactivas. Los dos procesos
usan reservas independientes y los push/PR no envían correos de prueba.

La fecha objetivo limita las descargas y la actualidad de las señales. La fecha
de generación y los controles de cierre conservan el reloj real: no se retrodata
el informe ni se mezclan cotizaciones asiáticas de la jornada siguiente.

Antes de SMTP se reserva una clave por usuario, destinatarios, sesión y tipo.
Las reejecuciones y trabajadores concurrentes no reciclan la reserva. Si SMTP
queda incierto, se conserva para evitar duplicados: **como máximo un intento**,
no entrega exactamente una vez. Un fallo incierto requiere revisión manual.
Las preferencias y destinatarios existentes se conservan.

Si el primer intento falla o queda incierto **después de reservar el envío**, la
recuperación no lo reenvía automáticamente. Así se evita duplicar un mensaje que
SMTP pudo aceptar. El intento de recuperación cubre arranques omitidos o fallos
anteriores a la reserva; no garantiza la entrega en la bandeja de entrada.

## Validación y publicación

La migración aditiva ya está instalada, sin informes privados ni entregas nuevas
creados por las pruebas. El runner falla de forma cerrada si no puede guardar
el informe o reservar el envío. Publicar el código es una acción separada:
hasta entonces la versión alojada conserva su funcionamiento anterior.

Para revertir, restaurar el código previo y conservar las tablas como evidencia,
sin borrar historiales ni reciclar reservas.
