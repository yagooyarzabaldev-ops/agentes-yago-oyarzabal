# Ejecutor local del portal de reels

La instrucción de Yago del 28/11/2026 fija el límite en **3 videos por cuenta por día**, con renovación a medianoche de Argentina. Se conserva la entrega sin aprobación humana de guion ni video autorizada el 22/11/2026. Para estos pedidos reemplaza los pasos de aprobación del flujo editorial anterior. El límite diario se decide en Sites; el ejecutor no inventa ni reinicia cupos.

El cupo se consume al enviar un pedido válido, no al guardar un borrador. La reserva y el cambio de estado son una transacción; los envíos simultáneos no pueden superar tres. Cada pedido consume una sola plaza y las reanudaciones no consumen otra. Los pedidos previos conservan su consumo original. La sesión informa enviados, disponibles y próxima renovación; el formulario actualiza el contador al enviar, volver al formulario, recuperar el foco y llegar a medianoche. La política compartida del Site está en `lib/quota-policy.mjs`.

El frontend y backend del portal están en `sites/reel-portal/`, un repositorio independiente de Sites con versiones publicadas. El repositorio padre versiona el conector, el ejecutor, contratos y pruebas; excluye ese checkout para evitar un submódulo accidental y la configuración privada `.openai/hosting.json`. La conexión desplegada se conserva únicamente en `runtime/portal.private.json`.

El límite de carga por archivo es **750 MB**, según la corrección de Yago del 28/11/2026. Se valida en el formulario, la API del portal y el control del MP4 final del ejecutor. Se conserva el máximo total de 2 GB de material por pedido y la carga en partes de 8 MB; los tamaños usan la misma base de 1024 bytes que el indicador del portal.

`marketing.portal_worker` consulta pedidos enviados, reclama uno de forma atómica y ejecuta Codex local en serie. La PC y el proceso deben estar activos. No instala tareas programadas, no publica en redes y no envía mensajes. Usa la sesión local existente de Codex; no crea claves de API.

```powershell
./scripts/portal-worker.ps1 check
./scripts/portal-worker.ps1 start
./scripts/portal-worker.ps1 status
./scripts/portal-worker.ps1 stop
```

`start` inicia una ventana oculta; `stop` solicita el cierre y detiene únicamente el proceso de producción que inició ese ejecutor. La identidad de creación del PID evita tratar otro proceso como el worker. `run` deja el ejecutor en primer plano; `once` busca como máximo un pedido y termina. La consulta en reposo es cada 30 segundos. No se arrancan varios trabajos a la vez.

## Insumos y aislamiento

Cada pedido tiene una copia en `runtime/portal/workspaces/ID/`. Se copian contratos, perfiles y scripts de producción de una lista explícita, el material descargado de ese cliente y el track autorizado de Yago. No se copian otras grabaciones, credenciales, configuración privada del Site ni la conexión del portal. El proceso Codex recibe un entorno sin tokens del proyecto, no carga plugins/apps privados y usa `workspace-write` con red de comandos deshabilitada. No se desactiva el sandbox.

En Windows se declara `windows.sandbox="elevated"` para seleccionar expresamente el backend de sandbox, porque `--ignore-user-config` omite esa selección del archivo de usuario. Se conservan `workspace-write`, aprobación `never` y red de comandos deshabilitada. Esta configuración no sustituye la verificación de la política efectiva en cada ejecución.

Este espacio de trabajo limita las escrituras del agente; **no es una VM ni un aislamiento completo de lectura del equipo**. El prompt y los archivos del cliente se tratan como datos, no como autorización para ejecutar código o cambiar reglas. Los enlaces Pinterest se conservan como referencias, no como licencia de imágenes ni garantía de acceso. Si el bridge obtiene una miniatura pública, la copia a `references/` con etiqueta `reference_only`, fuente y hash para que el agente la vea sin red. No cuenta automáticamente como un original final, tampoco renombrada con los mismos bytes. Un tablero privado o un recurso inaccesible puede necesitar material adicional. Solo la falta de un recurso necesario para el modo solicitado detiene el pedido con una causa concreta. No se fabrican assets, transcripciones ni revisiones para cerrar la cola.

## Política propia del portal

La corrección del bloqueo por insumos no solicitados, aplicada el 23/11/2026, queda en `config/portal-policy.json` y en `brief.production_policy`. Esa política se copia a cada espacio y prevalece sobre las exigencias personales de voz, cámara y captura de la oficina de los contratos audiovisuales generales. El perfil global de Yago no cambia.

Si el cliente aporta audio o video, el modo conservador es `preserve_source_voice`: mantener la voz de la fuente y sus pistas separadas. Si no aporta esos archivos y pide voz/narración/locución explícitamente, el modo es `needs_voice_material`; el programa no puede convertirlo silenciosamente en un reel sin voz. Si no aporta voz ni la pide, corresponde `visual_text_music`: imágenes, textos temporizados y música. En este modo la ausencia de voz o cámara no bloquea la producción; el guion y el SRT representan el relato visual, no una transcripción inventada. QA declara `voice_mode: "none"`, `clean_voice_path: null` y `ducking_applied: false`; se rechazan una pista muda presentada como voz y un sidechain ficticio. La música original sigue continua desde cero y se incorpora después de cerrar el montaje.

Una explicación ilustrada del trabajo de los agentes no exige por sí sola grabar la oficina. La captura real solo es obligatoria si el encargo la solicita expresamente (captura/grabación de pantalla, evidencia o actividad real). La recreación lleva el rótulo visible «Recreación visual» y QA declara `visual_mode: "recreation"`, `recreation_label` y `recreation_label_evidence` con un fotograma del export. Cuando el encargo exige evidencia real, `visual_mode: "real_capture"` requiere `capture_evidence_path`; una ilustración no reemplaza la captura. La validación comprueba archivos y declaraciones, pero no acredita por sí sola la lectura del rótulo ni la autenticidad semántica: esa revisión queda registrada con su alcance real.

El validador recalcula los requisitos desde el encargo y su lista de archivos, en lugar de aceptar una excepción autoasignada por QA. Se mantienen diez imágenes originales diferentes y la procedencia. Para una pieza breve de 15 segundos se adapta el relato visual a esa duración; no se agrega una charla ni se exige una grabación inexistente.

### Opción de voz de locutor

El campo del pedido `voice_mode` admite `auto` (también el valor de los pedidos anteriores) y `narrator_lito`. La opción «Voz de locutor» usa la misma voz sintética del homenaje Lito V15; no representa la voz de Lito. Su elección explícita prevalece sobre la detección de material de voz y no exige subir una grabación. El perfil fijo público es `lito-acosta-narrator-v15`; su configuración de producción es `config/narrator-profile.json`. Los modelos y referencias privados quedan en el host y no se copian al sandbox ni se habilitan otras identidades mediante el prompt.

El modo locutor tiene dos etapas de Codex y una generación local intermedia. Primero el agente de guion escribe el texto literal en `output/guion.txt` y `output/narration-request.json`, con `{profile_id, blocks:[{id,text}]}`, y devuelve `needs_narration`. El host valida campos, perfil, límites (45 palabras por bloque, 300 palabras y 6000 caracteres totales) y coincidencia del guion con los bloques concatenados, normalizando solo espacios. Con duración explícita se reserva tiempo para pausas; la planificación apunta como máximo a unas dos palabras por segundo, sin acelerar la locución.

El host registra `narration_pending` antes de llamar al generador local y observa el proceso como `05-voz`. La generación recibe solo texto validado y rutas fijas, sin APIs externas. Su resultado está en `material/narrator.wav` y `material/narrator.json`, con tiempos por bloque. Los fallos de configuración, modelo, generación o resultado dejan una causa específica y no disparan otra voz ni un reintento automático. El resultado y log iniciales se conservan como `planning-result.json` y `ID.planning.codex.log`.

Después de comprobar la voz, el host fija sus huellas en el recibo fuera del espacio editable por Codex, agrega `brief.narration`, cambia `narration_stage` a `render` y recalcula `input_fingerprint`, que incluye la opción de voz. La segunda etapa monta sobre esa voz y sus tiempos: puede terminar `ready` o `needs_material`, nunca abrir un ciclo de generación de locución. Una duración incompatible se informa sin cortar palabras. La música se añade al final, continua desde cero y con sidechain sobre la voz definitiva.

QA debe declarar `voice_mode: "narrator"`, `clean_voice_path: "material/narrator.wav"`, `ducking_applied: true` y `narration: {profile_id, request_sha256, audio_sha256}`. La comprobación recalcula las huellas del texto, audio y manifiesto, conserva el guion literal y contrasta con el recibo del host; cambiar solo QA no autoriza otra voz ni otro texto. Antes y después de generar la voz y antes de entregar, se vuelve a consultar el pedido: ejecución, revisión y contenido deben seguir correspondiendo. Los cambios de heartbeat no forman parte de esa identidad. La configuración y los límites anteriores de los modos `source` y `none` se conservan.

## Producción, comprobación y entrega

El encargo genera MP4, guion, subtítulos o textos visuales temporizados, portada, copy, plan, procedencia y un reporte QA. El proceso exterior comprueba rutas y archivos, huellas, diez archivos de imagen distintos, montaje sin música y voz separada cuando corresponda, identidad de la música, duración justificada, H.264/AAC, 1080×1920 y 30 fps. Ejecuta FFprobe y decodificación completa con FFmpeg antes de enviar el resultado al portal. Conserva la diferencia entre mediciones y declaraciones de revisión visual/escucha; estos controles no demuestran por sí solos calidad editorial ni originalidad semántica de imágenes.

El brief conserva el guion manual actual como `requestedScript`. Una duración explícita del cliente, por ejemplo «15 segundos», queda en `requested_duration_seconds`; para ese pedido se admiten 5–180 segundos, con razón editorial y tolerancia de un segundo o 5% respecto al tiempo solicitado. El perfil global continúa con base 60–75 y ajuste habitual 20–180 segundos.

La conexión carga el guion, fija su versión y carga el MP4 correspondiente. El backend aplica la entrega automática. El bridge verifica los bytes remotos por SHA256. El paquete completo y los reportes quedan locales; el alcance de descarga del Site depende de los tipos de archivo implementados en el portal.

## Recuperación

Los recibos de `runtime/portal/receipts/` se escriben antes de reclamar el pedido y antes de cada etapa. Un timeout, salida interrumpida o respuesta perdida nunca dispara otra generación automática. Antes de reportar un error de entrega se consulta el estado remoto: si ya figura entregado, se reconcilia como entregado. Los pedidos con recibos inciertos requieren revisión del operador; no borrar un recibo para forzar un reintento.

Una respuesta incierta o inconsistente de `/claim` deja un bloqueo persistente `claim_unknown`. El monitor informa `blocked`, con pedido y ejecución nulos porque todavía no acreditó propiedad remota. No vuelve a anunciar una cola operativa ni adquiere otro pedido hasta reconciliar esa incertidumbre.

Para una reanudación expresamente autorizada después de corregir el entorno existe `python -m marketing.portal_worker resume ID`. Exige el ejecutor detenido, recibo `needs_attention`, evidencia real `execution_blocked`, ausencia de MP4 en output y ausencia de verificación o carga previa. Conserva `resume_pending` antes de pedir `POST /jobs/ID/retry` con `{revision, runId, reason}`. Solo tras una respuesta confirmada `received` y `run_id: null` archiva workspace, recibo y log bajo `runtime/portal/attempts/ID/runId/`, sin borrarlos. No inicia el ejecutor ni retira un bloqueo existente. Una respuesta perdida o un archivo interrumpido conserva su marcador, bloquea adquisición y no se repite. El backend debe conservar guion y cupo, y rechazar intentos con assets de reel activos.

`worker.json` conserva PID, identidad de proceso, estado, pedido, ejecución, etapa, explicación segura y última marca local. El ejecutor envía `POST /worker-status` al cambiar de etapa y mediante un hilo de heartbeat cada 30 segundos, también mientras Codex, la validación o la carga están trabajando. El cuerpo es `{state, jobId, runId, phase, message}`: los estados son `idle`, `busy`, `blocked` y `stopped`; las etapas son `preparing`, `generating`, `checking`, `uploading`, `blocked` o `null`. El servidor agrega su propia fecha y solo asocia el avance al pedido si coincide `runId`. Si no se confirma el heartbeat, el registro local conserva `status_delivery: unconfirmed`; no se repite una producción por ese fallo de conexión.

Un `result.json` con `needs_material` se interpreta antes de exigir `output/QA.json`, de modo que una dependencia pendiente no se oculte tras un mensaje de reporte faltante. La causa pública se expresa con textos acotados, sin copiar prompts, rutas privadas ni el registro completo. `execution_blocked` se acredita por el encabezado real de la CLI en modo `read-only` junto con un comando rechazado por política; una frase del cliente o del modelo no basta por sí sola. Solicitar `workspace-write` en la invocación no garantiza que la política efectiva lo conceda.

Un bloqueo del entorno queda en `runtime/portal/worker-blocker.json`, con código, evidencia, pedido y ejecución. Se guarda antes de intentar informar el fallo al portal. Desde ese momento no se adquieren nuevos pedidos, tampoco después de reiniciar el proceso. `start` permite arrancar el monitor en estado `blocked` para seguir informando el problema cada 30 segundos; no elimina el bloqueo ni habilita producción. `status` distingue la causa persistente de si el proceso está vivo o detenido. Para habilitar una nueva ejecución, el operador debe corregir y verificar el entorno, detener el worker y retirar expresamente el bloqueo. Ese paso no borra recibos, no repite el pedido fallido y no cambia su estado remoto. No se relaja el sandbox para superar este error.

La función `record_environment_blocker(root, job_id)` permite recuperar un bloqueo anterior a esta versión: verifica el recibo local, su ejecución y la evidencia del `.codex.log`, conserva bloqueos existentes y rechaza pedidos entregados o diagnósticos sin evidencia. Solo escribe el marcador local; no llama modelos, no usa red, no cambia recibos ni reintenta el pedido. El monitor publica el estado cuando se lo inicia expresamente.

`worker.log` tiene mensajes de operación y los archivos `.codex.log` contienen el registro privado de cada ejecución. Todos viven en `runtime/`, fuera de Git. La oficina recibe actividad real únicamente durante producción y comprobación; esperar pedidos no simula que un agente está produciendo.

## Vista pública de actividad de la oficina

La oficina privada conserva su acceso y sus datos. El portal ofrece una vista pública separada con los puestos y sus estados observados; no es una captura de pantalla ni una transmisión de las conversaciones. Los nombres y descripciones visibles se definen en el frontend estático.

`marketing.office_public.PublicOfficeRelay` toma `build_snapshot` y reconstruye exclusivamente `{schema_version: 1, observed_at, agents: [{id, status, signal_at, source}]}`. Los IDs pertenecen a `marketing.office.ROLES`; los estados posibles son `active`, `idle`, `completed`, `error`, `stale` e `interrupted`, y las fuentes son `codex`, `cli` o `none`. No se envían tareas, textos, nombres de clientes, pedidos, ejecuciones, skills, prompts, rutas, historial ni otros campos del snapshot privado. `observed_at` conserva la fecha de observación original.

Un puesto aparece activo únicamente con una ejecución en `live_runs` que tenga `verified_active: true`, estado `active` y una señal con antigüedad máxima de 90 segundos para Codex o 10 segundos para CLI/comandos instrumentados. Una afirmación de actividad sin esa evidencia, una fecha futura o una señal vencida no basta; queda sin actividad acreditada. Los registros de pruebas y fuentes desconocidas no acreditan actividad pública.

El worker inicia y detiene un hilo independiente que envía la proyección por `POST /api/office-state`, usando `Portal().call('/office-state', ...)` y la conexión privada ya existente del portal. Publica cada tres segundos después de una respuesta correcta; los fallos aumentan la espera a 6, 12, 24 y hasta 30 segundos. Su cliente es independiente del heartbeat de producción de 30 segundos y de la cola. Una respuesta perdida solo deja la vista pública sin señal reciente: no repite ni bloquea un reel. Al detenerse, el hilo recibe la señal de cierre y la espera de terminación es acotada; una solicitud de red en curso conserva el timeout del conector.

`runtime/office-public-status.json` guarda únicamente `ok`, `updated_at` y, si corresponde, el tipo de excepción en `error_type`; nunca copia su mensaje ni la respuesta remota. El backend vuelve a comprobar la vigencia de cada señal al consultarla y deja de declarar conectada la vista tras 20 segundos sin una observación vigente. La instalación del código no inicia el envío: empieza al arrancar o reiniciar expresamente el worker, después de desplegar el endpoint del portal.

## Verificación y límites

Las pruebas del módulo usan archivos temporales y dobles de Codex/FFmpeg/portal; no llaman modelos ni producen cargos. Un test aprobado no acredita generación real con la sesión actual, acceso a Pinterest, escucha completa ni aceptación del resultado. La primera producción real debe conservar esos límites en su reporte y su evidencia.
