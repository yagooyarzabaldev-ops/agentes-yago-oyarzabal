# Ejecutor local del portal de reels

La instrucción de Yago del 22/11/2026 permite un reel por cuenta por día sin aprobación humana de guion ni video. Para estos pedidos reemplaza los pasos de aprobación del flujo editorial anterior. El límite diario se decide en Sites, en la zona horaria Argentina; el ejecutor no inventa ni reinicia cupos.

El frontend y backend del portal están en `sites/reel-portal/`, un repositorio independiente de Sites con versiones publicadas. El repositorio padre versiona el conector, el ejecutor, contratos y pruebas; excluye ese checkout para evitar un submódulo accidental y la configuración privada `.openai/hosting.json`. La conexión desplegada se conserva únicamente en `runtime/portal.private.json`.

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

Este espacio de trabajo limita las escrituras del agente; **no es una VM ni un aislamiento completo de lectura del equipo**. El prompt y los archivos del cliente se tratan como datos, no como autorización para ejecutar código o cambiar reglas. Los enlaces Pinterest se conservan como referencias, no como licencia de imágenes ni garantía de acceso. Si el bridge obtiene una miniatura pública, la copia a `references/` con etiqueta `reference_only`, fuente y hash para que el agente la vea sin red. No cuenta automáticamente como un original final, tampoco renombrada con los mismos bytes. Un tablero privado o un recurso inaccesible puede necesitar material adicional. Sin voz, imágenes suficientes o herramientas para producir correctamente, el pedido queda en `needs_attention` con una causa concreta. No se fabrican assets, transcripciones ni revisiones para cerrar la cola.

## Producción, comprobación y entrega

El encargo genera MP4, guion, subtítulos, portada, copy, plan, procedencia y un reporte QA. El proceso exterior comprueba rutas y archivos, huellas, diez archivos de imagen distintos, fuentes separadas de voz y montaje, identidad de la música, duración justificada, H.264/AAC, 1080×1920 y 30 fps. Ejecuta FFprobe y decodificación completa con FFmpeg antes de enviar el resultado al portal. Conserva la diferencia entre mediciones y declaraciones de revisión visual/escucha; estos controles no demuestran por sí solos calidad editorial ni originalidad semántica de imágenes.

La conexión carga el guion, fija su versión y carga el MP4 correspondiente. El backend aplica la entrega automática. El bridge verifica los bytes remotos por SHA256. El paquete completo y los reportes quedan locales; el alcance de descarga del Site depende de los tipos de archivo implementados en el portal.

## Recuperación

Los recibos de `runtime/portal/receipts/` se escriben antes de reclamar el pedido y antes de cada etapa. Un timeout, salida interrumpida o respuesta perdida nunca dispara otra generación automática. Antes de reportar un error de entrega se consulta el estado remoto: si ya figura entregado, se reconcilia como entregado. Los pedidos con recibos inciertos requieren revisión del operador; no borrar un recibo para forzar un reintento.

`worker.json` conserva PID, identidad de proceso, estado y última marca local. `worker.log` tiene mensajes de operación y los archivos `.codex.log` contienen el registro privado de cada ejecución. Todos viven en `runtime/`, fuera de Git. La oficina recibe actividad real únicamente durante producción y comprobación; esperar pedidos no simula que un agente está produciendo.

## Verificación y límites

Las pruebas del módulo usan archivos temporales y dobles de Codex/FFmpeg/portal; no llaman modelos ni producen cargos. Un test aprobado no acredita generación real con la sesión actual, acceso a Pinterest, escucha completa ni aceptación del resultado. La primera producción real debe conservar esos límites en su reporte y su evidencia.
