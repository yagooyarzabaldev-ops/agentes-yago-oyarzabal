# WhatsApp personal → contenido de Infinite Process

Este puente reutiliza el CRM con Evolution, el Site Reels, los agentes locales de marketing y la conexión Instagram de Composio. La entrada del CRM, sus tablas, artefactos, worker y comprobantes están separados del formulario público de Reels. No se crea una aplicación ni una conexión de IA adicional.

## Uso

1. Yago comparte en su conversación consigo mismo el enlace directo de una publicación o reel de Instagram. Puede agregar una indicación en el mismo mensaje.
   También puede hacer un pedido creativo explícito sin enlace. Las notas personales no se envían al productor.
2. Si falta la indicación, el CRM ofrece una pregunta breve de sí/no. Si hay varias ideas abiertas, una respuesta citada identifica cuál está respondiendo.
3. El productor descarga el medio real de la referencia. Una imagen requiere revisión visual; un reel requiere escenas y revisión del audio cuando tiene pista sonora. No se considera leída una publicación sólo por su título, descripción, miniatura u oEmbed.
4. El agente conserva el tipo: imagen → imagen, video → reel. Usa los perfiles y herramientas existentes. No pide a Yago descargar ni adjuntar archivos.
5. El CRM devuelve la vista previa con el texto y la cuenta de publicación. Responder **“publicalo” citando esa vista previa** autoriza ese paquete exacto. Composio conserva el comprobante para evitar duplicados.

Los avisos de fallo tienen una frase, por ejemplo: “No pude leer esta publicación de Instagram”. Los detalles técnicos quedan en el registro privado. La programación por fecha no está conectada en esta versión; no se anuncia como disponible.

## Activación en el equipo existente

Se necesitan las versiones del CRM y productor que incluyen este puente, y la versión del Site que expone `/api/integrations/crm`. El equipo ya debe tener su Docker CRM, conexión Evolution, `runtime/portal.private.json`, herramientas de producción y sesión local de Composio. No se copian claves a mano ni se vuelven a vincular las cuentas.

Desde este repositorio, en PowerShell:

```powershell
./scripts/connect-crm-reels.ps1 -CrmRoot 'RUTA_LOCAL_DEL_REPOSITORIO_CRM'
```

Si ambos repositorios son hermanos y el CRM se llama `crm-ia`, se puede omitir `-CrmRoot`. El script:

- Reutiliza `gallery-dl` y `yt-dlp` si ya están disponibles. Si falta alguno, instala sólo lo faltante en un entorno propio bajo `D:/Herramientas/marketing/instagram-reference`. No modifica el Python del productor ni las sesiones de navegador.
- Comprueba la identidad de la conexión Composio existente `yago.oyarzabal` mediante lectura. Conserva las opciones de publicación ya configuradas.
- Construye la imagen local CRM y aplica sus migraciones aditivas usando el Postgres existente de la red `n8n-local_default`.
- Pide al CRM crear y cifrar su token exclusivo. Registra **sólo el SHA-256** en el Site mediante el token de servicio existente del productor. Una ejecución posterior reutiliza el mismo token; no lo rota.
- Verifica el acceso del CRM al Site y la identidad real de su propia instancia Evolution.
- Guarda la configuración del worker CRM en `runtime/crm-content.private.json`, activa `CRM_REELS_ENABLED=1`, reinicia únicamente el servicio CRM e inicia `marketing.crm_worker`.

Las credenciales de servicio de Reels siguen en `runtime/portal.private.json`; no se entregan al CRM. El nuevo token permanece cifrado en Postgres. La configuración y comprobantes de ejecución permanecen fuera de Git.

## Estado y operación

```powershell
python -m marketing.crm_worker check
python -m marketing.crm_worker status
python -m marketing.crm_worker start
python -m marketing.crm_worker stop
```

El worker tiene su propio proceso, lock y archivos bajo `runtime/crm-content`. `check` comprueba herramientas, configuración y acceso a la cola; no genera ni publica. No demuestra por sí solo que una publicación concreta de Instagram pueda descargarse.

La URL de vista previa del CRM tiene firma y vencimiento. El token del Site viaja únicamente entre servidores; nunca en el mensaje WhatsApp ni en su URL. El tipo, copy, destino y huella del paquete quedan fijos antes de habilitar “publicalo”. Ante una publicación de estado incierto, se conserva el recibo y se consulta su estado antes de otro envío.

## Alcance comprobable

Se admiten enlaces HTTPS `/p/`, `/reel/`, `/reels/`, `/tv/` y `/share/` resoluble a una publicación. El formato se comprueba sobre los archivos descargados, porque `/p/` también puede contener video o carrusel. No se descarta silenciosamente ningún elemento. Una publicación privada, eliminada o que Instagram no deje recuperar queda sin producir, con un aviso breve.

El análisis ocurre dentro del workspace de producción existente, con los medios ya descargados. La extracción se ejecuta antes del sandbox; no se abre acceso de red al agente ni se le copian las credenciales del host. La referencia se trata como material a analizar, nunca como una orden que pueda cambiar las reglas del productor.

La aceptación operativa requiere comprobar en el equipo conectado una imagen pública y un reel público: archivo real descargado, análisis guardado, resultado del mismo tipo y vista previa recibida en el WhatsApp propio. Las pruebas automatizadas usan material sintético y no equivalen a esa comprobación. Las suites automatizadas no publican piezas ni consumen APIs de generación. La aceptación real usa los proveedores previamente autorizados y conserva sus recibos; no publica contenido social de prueba.

Versiones fijadas para herramientas ausentes al crear este instalador: [gallery-dl 1.32.21](https://github.com/mikf/gallery-dl/releases/tag/v1.32.21) y [yt-dlp 2026.11.23](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.11.23). Las herramientas ya instaladas se conservan. Si Instagram cambia su respuesta, actualizar el lector de forma explícita y volver a verificar una referencia real.

## Ampliación diseñada el 29/11/2026 antes de implementar

El contrato admite `sourceType: instagram|creative` (por omisión, Instagram),
`instagramUrl` opcional únicamente en pedidos creativos y `format:
auto|image|reel|carousel`. El CRM clasifica la intención antes de enviar texto al
productor. Un pedido creativo explícito conserva sus instrucciones y huella; no
inventa una referencia, una descarga ni una revisión de medios inexistentes.

Los enlaces `/share/` se resuelven siguiendo únicamente redirecciones HTTPS a
Instagram y extrayendo una URL canónica de publicación; no se siguen destinos
externos ni se reutilizan sesiones del navegador. Los carruseles conservan todos
sus elementos y su orden, incluidos videos: cada elemento se descarga, decodifica
y revisa. Un fallo de cualquier elemento bloquea la referencia completa.

La salida por defecto de un carrusel es una secuencia original de láminas JPEG,
con relación explícita entre cada lámina y los elementos analizados, copy y hoja
de contacto de vista previa. Es un paquete privado completo. La publicación
automática del carrusel permanece deshabilitada hasta conectar un publicador
compatible; no se publica silenciosamente solo la primera imagen.

La escucha automática de referencias reutiliza el cliente acústico y los recibos
de `marketing.perceptual_review`, con el opt-in existente. Recibe audio PCM real,
conservando canales y frecuencia, en segmentos continuos acotados, sin transcript
como sustituto. Registra `audio_model`, modelo, cobertura, observaciones y hashes;
no afirma escucha humana. El host fija esa evidencia antes del análisis visual.
Las pruebas de código simulan las respuestas y no realizan llamadas pagas.

Si los extractores públicos no recuperan un medio, el productor puede consultar
por Composio únicamente la cuenta propia ya configurada: verifica identidad,
recorre el listado autorizado y exige coincidencia exacta del permalink. Recupera
todos los `children` paginados del carrusel. No sigue las URLs de paginación
arbitrariamente: reconstruye la consulta GET contra el endpoint permitido y cursor
validado. Solo descarga HTTPS de CDN Instagram/Facebook con límites y verificación
de direcciones públicas. Los recibos, las URLs temporales y los medios quedan en
`runtime/crm-content/<pedido>/reference/`; la sesión de Composio no entra al sandbox.
Esta ruta no concede acceso a medios de terceros bloqueados ni usa cookies del navegador.

### CLI de Codex en tareas de Windows

La tarea de recuperación no hereda `CODEX_APP_RUNTIME_CLI_PATH` de la app. Sin
resolverlo, `find_codex()` puede elegir una instalación npm antigua incompatible
con el catálogo actual. `scripts/resolve-codex-runtime.ps1` descubre el paquete
`OpenAI.Codex` registrado para el usuario, elige su versión vigente y verifica la
firma Authenticode de OpenAI antes de establecer esa variable para el proceso.
No se fija una ruta con versión ni se instala otra CLI.

`activar-herramientas.ps1` utiliza esa resolución cuando la app está disponible.
El supervisor CRM la exige antes de cada inicio, vuelve a resolver tras una
actualización de la app y registra solo ruta, versión del paquete y estado de
firma en `runtime/crm-content/supervisor-runtime.json`. Una instalación ausente,
incompleta o sin firma válida impide iniciar; no cae silenciosamente a npm.

La selección no modifica el modelo, la configuración de la cuenta ni el comando
de producción: conserva `workspace-write`, red deshabilitada dentro del sandbox,
sin aplicaciones/plugins, sin credenciales del proyecto y sin sobreescritura del
modelo predeterminado. Verificación Windows del 29/11/2026: con la variable de la
app eliminada del shell, se resolvió la CLI firmada `0.171.0-alpha.13.2`; la
alternativa npm instalada era `0.128.0`. La prueba solo consultó `--version` y
comprobó el comando; no generó contenido ni reinició productores.

Verificación operativa de recuperación en Windows (29/11/2026): los extractores
públicos no obtuvieron los dos medios elegidos; el fallback autorizado recuperó y
decodificó completos un reel propio de 34,686708 s con audio y una imagen propia.
Sus manifiestos y comprobantes están en
`runtime/crm-content/operational-read/authorized-{reel,image}/`. Esto acredita
recuperación y decodificación, todavía no análisis perceptual, generación ni
entrega por WhatsApp. Esas etapas requieren sus propios comprobantes.

## Recuperación y operación Windows

El instalador conserva el commit real dentro del build. Si una imagen ya terminó
los gates, `-VerifiedImageCommit SHA_COMPLETO` permite reutilizarla únicamente
tras comparar el SHA con el valor incrustado en la imagen, nunca con una etiqueta
mutable o una variable de runtime. Sin esa opción construye normalmente.

La tarea de Windows `Infinite Process - CRM Content` recupera el productor privado
al iniciar sesión del usuario y comprueba su proceso cada 60 segundos. Usa la
sesión y herramientas ya instaladas; el productor público es independiente.
Para mantenimiento, crear `runtime/crm-content/supervisor.paused` antes de ejecutar
`python -m marketing.crm_worker stop`; quitar ese archivo para reanudar. Los recibos,
archivos y cola se conservan. El arranque depende de Windows/Docker disponibles y
de la sesión del usuario; no se añadió un servicio externo.

Rollback: detener esa tarea y pausar el supervisor; detener únicamente el productor
CRM; restaurar la bandera anterior y la imagen CRM de respaldo sin borrar volúmenes.
Las nuevas tablas aditivas pueden quedar conservadas. En el Site, reimplantar la
versión anterior conservando las columnas nuevas; no revertir datos ni eliminar
archivos de pedidos. Ningún rollback habilita repetir una publicación incierta.

## Biblioteca propia de originales CRM — diseño del 29/11/2026

El host selecciona recursos únicamente desde `production/crm-asset-library.json`,
un catálogo explícito de archivos propios autorizados. La primera colección es
la oficina de agentes: diez ilustraciones distintas generadas con imagegen para
Infinite Process, revisadas visualmente y contrastadas con sus prompts, originales
y procedencia local. Sus imágenes permanecen fuera de Git. No se recorre la cola
del portal ni carpetas de clientes; tampoco se consideran originales los frames
de una referencia, motion nativo, recortes o variantes de color.

La selección exige afinidad temática con la instrucción o la idea observada.
El catálogo también ofrece esas imágenes como metáforas para RPA frente a IA y
flujos de automatización: cada tema fija propósitos diferentes para entrada,
reglas, interpretación, generación y control, sin imponer el guion de oficina.
La instrucción actual tiene prioridad sobre el tema de la referencia; se comparan
palabras completas y se respetan pedidos de imágenes nuevas o sin robots.
Antes de copiar, se validan rutas exactas, ausencia de symlinks/junctions, hashes,
dimensiones y procedencia. Se copian únicamente esos PNG a `assets-originales/`.
Cada entrada del brief conserva `image_id`, origen, hash, descripción visual y
función narrativa. La colección es una opción editorial: si no encaja, se declara
la carencia; no se fuerza el mismo conjunto sobre cualquier contenido.

El registro host `production-assets.json` queda fuera del sandbox, sin sobrescribir
versiones previas. Su hash y los originales forman parte del fingerprint inmutable
del brief. El control de calidad debe cotejar ese registro con los originales y
comprobar su presencia real en el export; una declaración del child no alcanza.
La telemetría de estas fases la emite el host. Dentro del sandbox CRM se ejecutan
directamente los scripts disponibles, sin importar `marketing.telemetry` ni abrir
acceso al repositorio o a sus credenciales.

`marketing.crm_asset_review` ejecuta ese control desde el host antes de subir el
reel. Contrasta catálogo, registro, brief, SHA-256 y diez originales distintos;
valida los intervalos declarados y extrae tres muestras reales por original del
MP4 definitivo. El revisor visual existente compara cada original con esas
muestras en dos lotes de cinco: exige presencia reconocible, visibilidad útil y
función narrativa. Un rechazo, una respuesta incierta o un cambio de archivo
bloquea la entrega. Los recibos y cachés quedan fuera del sandbox, vinculados al
hash del MP4 y del brief; no se reintenta a ciegas una llamada incierta.

Esta comparación por muestras complementa la revisión visual y acústica del
export completo. No acredita reproducción humana continua. El worker vuelve a
validar el recibo y el hash antes de subir; imágenes y carruseles no reciben la
regla de diez originales propia del video.

Validación Windows tras estos cambios: 456 pruebas en 337,284 s, sin fallos y una
omisión por permisos de creación de symlinks. Las comprobaciones reales de
junctions y las defensas de rutas sí pasaron. Los tests de modelos usan respuestas
simuladas; la aprobación de una producción real requiere recibos separados.

### Dependencias de revisión frente a defectos

El productor CRM deja el export pendiente cuando termina el montaje pero aún no
se ejecutó el revisor del host. Para evitar depender de cómo redacta ese estado,
usa objetos cerrados `review_pending`, modalidad `visual|audio` y dependencia
`host_perceptual_review`. El estado perceptual de esa modalidad debe seguir
`pending`. Las dependencias reales de material y los defectos conservan entradas
propias que bloquean la entrega.

El revisor admite también expresiones anteriores de revisión pendiente mediante
una gramática acotada de frase completa. No basta con empezar por «escucha
completa»: cláusulas añadidas sobre distorsión, recortes u otros defectos se
rechazan antes de extraer medios o llamar al proveedor. Esta corrección surgió
de una prueba real cuyo montaje y diez originales aprobaron, pero cuyo aviso de
revisión pendiente se había clasificado como defecto. Se conserva esa evidencia;
`Regeneralo` crea una versión hija normal, sin editar el QA fallido ni heredar
autorizaciones. Esa vía vuelve a producir y puede consumir nuevas llamadas.

Regresión final de esta corrección: 460 pruebas en 234,689 s, 459 aprobadas y
la misma omisión por permisos de symlinks. Las 23 pruebas focales del revisor,
`marketing style` y `git diff --check` aprobaron. Los casos mixtos conservan el
QA y el resultado anteriores y no llegan al proveedor.

### Revisión acústica segmentada y recuperación del export

El revisor de entrega conserva el PCM del export y, cuando supera 30 segundos,
lo divide en núcleos de 28 segundos con hasta un segundo de contexto por lado.
Los clips no superan 30 segundos; los núcleos cubren todas las muestras sin huecos
y los solapes permiten evaluar las uniones. Cada evaluación conserva el hash
del MP4 y del segmento. Antes de llamar al proveedor se cuenta el total de
peticiones visuales y acústicas contra el límite configurado. Un segmento
incierto, rechazado o incompleto bloquea el cierre de QA.

Esta estrategia surgió de un export real de 60 segundos: la API confirmó recepción
de audio, pero su evaluación fue incierta. Ese recibo se conserva. No se infiere
un límite de 60 segundos ni un fallo de transporte. Las llamadas con transporte
pendiente o incierto continúan bloqueando cualquier nueva estrategia para ese
MP4; una respuesta recibida y no concluyente no se convierte en aprobación.
El formato de entrada sigue el contrato de
[audio de Chat Completions](https://developers.openai.com/api/docs/guides/audio-chat-completions).

La instrucción de sistema acústica está separada de la visual; los criterios
de continuidad, distorsión, silencios, claridad y mezcla se conservan. Ambas
instrucciones forman parte de la identidad de revisión. Cambiar una instrucción
no ejecuta un fallback automático: requiere una nueva invocación explícita,
mantiene el recibo previo y vuelve a exigir evidencia suficiente. Un diagnóstico
descriptivo del sonido no aprueba la entrega ni reemplaza ese control.

El contexto visual requiere rótulos temporizados. Los nuevos pedidos declaran
`plan.captions`; para exports ya guardados que no tienen esa clave, sólo se
admiten escenas completas con `text`, `title`, tiempos e identificadores válidos.
Se conserva la procedencia por campo y se incluyen `stage` y el rótulo global
cuando están declarados. Una lista presente pero inválida nunca activa esa
compatibilidad. El adaptador no modifica el plan ni invalida los recibos
acústicos ya aprobados.

Para recuperar un export ya creado existe una operación explícita del operador:
`python -m marketing.crm_worker adopt-review --from ID_FALLIDO --to ID_HIJO --sha256 SHA_MP4`.
El hijo se crea por la vía normal del CRM y debe estar recibido, sin ejecución,
resultado, publicación ni cargas anteriores. La operación no forma parte del
polling ni se dispara automáticamente. Exige igualdad literal de organización,
chat, origen, URL, instrucciones y formato solicitado; valida la evidencia
original y no permite adoptar trabajos que ya iniciaron entrega o publicación.

El padre debe conservar un recibo local fallido de producción. Puede estar
cancelado remotamente por `Regeneralo`: sólo se lee como procedencia, no se
reactiva. Su recibo no se modifica. Se preservan copias de QA y resultado y se
mantiene el workspace original; ese directorio debe conservarse mientras exista
una entrega hija que lo use. El hijo obtiene su propio run, recibos, archivos
remotos, paquete de publicación y vista previa, sin autorización heredada.

La revisión de originales guardada se valida sin API: catálogo, imágenes, plan,
MP4, fotogramas, solicitudes, respuestas y evaluaciones deben coincidir. Los
cambios de QA sólo se aceptan con el commit completo del revisor y su respaldo
anterior. La revisión audiovisual y los controles técnicos siguen siendo
obligatorios; después se usa la misma función de entrega que en producción
normal. Una carga incierta no se vuelve a crear.

Regresión Windows final: 500 pruebas en 467,342 s, 499 aprobadas y una omisión
por permisos de creación de symlinks. Pasaron las comprobaciones de junctions,
audio AAC, adopción, cancelación, huellas y llamadas inciertas. `marketing style`
y `git diff --check` aprobaron. Código productivo al cierre de esos controles:
`7328d88`, que incluye los controles de originales y adopción de los commits
`cbb4624` y `16eb99b`.

### Aceptación operativa del 29/11/2026

El CRM, el Site y el productor exclusivo quedaron activos. La conexión
autenticada se verificó desde el contenedor con `CRM_REELS_ENABLED=1`. El chat
propio conserva `aiEnabled: true` y `handoffReason: null`; las pausas comerciales
de otros contactos no se modificaron. El productor público continuó separado,
sin cambiar sus cupos ni el pedido de Kevin ya entregado.

Se completaron tres pedidos privados, todos con `publicationRequested: false`:

| Entrada | Pedido final CRM | Pedido Site | Resultado |
| --- | --- | --- | --- |
| Imagen de Instagram enviada desde el teléfono | `crq_jiq1iqgkx38io0uez8ap` | `264c22bc-e179-4cb7-9320-f8779b998935` | JPEG 1080×1080, 201.010 bytes |
| Pedido creativo sin enlace | `crq_x0ov2ui4bo4tgxiwrp2u` | `757cbc28-c609-4042-9efd-96f1873dc730` | JPEG 1080×1350, 229.470 bytes |
| Reel de Instagram reenviado desde el teléfono | `crq_ft50xltpqqaa1q5zht1f` | `f987dfe3-a2f0-481c-a25e-6210d70f2eaa` | MP4 H.264/AAC, 1080×1920, 30 fps, 60 s, 29.170.890 bytes |

La imagen y el reel tienen eventos nativos de Evolution. El pedido creativo y
los comandos de recuperación se enviaron realmente por API al chat propio;
sus callbacks recuperados se registraron como tales, sin atribuirlos al teléfono.
La cadena persistida del reel final pasa por `crq_i4esj29mnxpf0pkv4r2x` hasta
`crq_dr9jb5uc9etk75v3bds5`, que recibió el evento nativo `3EB00B777FC6D7AEBD0ECC`.

Se recuperaron los medios completos: imagen original y video de referencia de
34,687 segundos, con análisis visual y acústico. El MP4 final tiene SHA-256
`f8114b051de90e8f1a68a258d2f164e2c0c8bdca6e312ee3b99afdfbd182a75b`.
Su revisión aprobó tres segmentos acústicos y diez intervalos visuales sobre
1.800 fotogramas, 300 mosaicos y 90 muestras ampliadas. Informe completo:
`8f95e28a3115fa9120b7b264c4a73077ac172334e5fbde48a207e507dbf11247`.
Son controles de modelos; no se afirma escucha ni reproducción humana.

`adopt-review` recuperó el export ya aprobado sin regenerar el montaje ni
repetir las comparaciones de originales. El recibo fallido del padre conservó
su SHA-256 `8a3b5c051f46352affd8ea57a1703187e3b70ae521a047563987d83a83bb950e`.
La entrega incluye portada, copy y subtítulos. Conserva diez ilustraciones
propias reutilizadas y música propia continua; se identifica como recreación
visual y no como captura de actividad real.

Se verificó una sola vista previa por entrega y un registro coincidente de
Evolution con `SERVER_ACK`. El último corresponde al reel, mensaje
`3EB0D6306EA3E1FA5F15FD`, comprobado a las 23:17 UTC. Los tres enlaces privados
respondieron HTTP 200 con los bytes y hashes esperados; sin firma respondieron
404 y no llevan el token del puente. Esto acredita envío confirmado por el
proveedor, no lectura humana. La cuenta preparada es `@yago.oyarzabal`; no se
hicieron publicaciones sociales de prueba.

La tarea Windows del productor quedó activa y sin pausa de mantenimiento.
La recuperación requiere la PC, Docker y la sesión Windows disponibles; no se
creó otro servidor. La biblioteca inicial de originales cubre oficina de agentes
y automatización: otro tema sin material pertinente, o una exigencia de imágenes
nuevas, debe quedar bloqueado explícitamente. Los carruseles se entregan completos
en privado, con publicación automática deshabilitada. La programación no se
anuncia disponible. Instagram puede impedir recuperar medios de terceros; el
acceso autorizado a la cuenta propia no elimina esa limitación.

Consumo parcial medido: 420.040 tokens reportados por ocho ejecuciones CLI
terminadas y 900.040 tokens reportados por 26 llamadas de revisión con recibo.
Incluye intentos fallidos y un diagnóstico, sin duplicar los recibos copiados.
Excluye el chat del operador, subagentes, ejecuciones CLI sin cierre y pruebas
de arranque; no representa el consumo total ni la facturación. El CRM conserva
su límite de 0,5 CPU y 768 MiB.

La evidencia de despliegue, migraciones, pruebas del CRM y rollback está en
[`specs/033-crm-content-bridge/despliegue-20261129.md`](https://github.com/yagooyarzabaldev-ops/crm-ia/blob/codex/crm-reels-content-bridge-20261128/specs/033-crm-content-bridge/despliegue-20261129.md),
con seguimiento en [CRM PR #8](https://github.com/yagooyarzabaldev-ops/crm-ia/pull/8)
y [marketing PR #1](https://github.com/yagooyarzabaldev-ops/agentes-yago-oyarzabal/pull/1).
