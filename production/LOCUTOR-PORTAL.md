# Locutor del portal

Yago pidió el 23/11/2026 ofrecer la voz de narrador usada en el homenaje de Lito Acosta para leer los guiones de los pedidos nuevos. Es una opción expresa del formulario, no el reemplazo de la voz de los archivos aportados ni una imitación de Lito. El valor persistido es `voice_mode: narrator_lito`; `auto` conserva el comportamiento anterior.

`config/narrator-profile.json` fija la referencia seca y los parámetros de la narración V15, conservada en las versiones posteriores del homenaje. El motor Qwen3 local funciona en CPU con dos hilos. No requiere una clave de API, no descarga modelos al producir y no transmite la muestra a un servicio externo. El archivo de referencia, el modelo y las voces generadas permanecen fuera de Git.

La instalación administrativa se guarda en `runtime/narrator.private.json`, con `schema_version: 1`, `enabled: true`, `profile_id: lito-acosta-narrator-v15` y rutas absolutas para `python_executable`, `cpu_runtime`, `model_dir`, `model_manifest`, `reference_audio` y `reference_manifest`. Esas rutas se configuran en el host y nunca provienen del prompt del cliente. El modelo y los archivos originales se leen sin modificarlos.

Tras activar las herramientas del proyecto, `python -m marketing.narrator preflight` comprueba la instalación y sus huellas sin cargar el modelo. Esa comprobación lee los archivos completos del modelo; no forma parte del heartbeat ni del diagnóstico rápido del worker.

El contrato de dos etapas, las guardas del pedido y la entrega se describen en `production/PORTAL-AUTOMATICO.md`. Para una ejecución local explícita, preparar `output/narration-request.json` en una carpeta privada de producción y usar `python -m marketing.narrator generate --workspace RUTA_ABSOLUTA`. En producción se instrumenta el proceso real con `marketing.telemetry` o con el contexto de actividad del worker. No ejecutar directamente el subcomando interno `_child`.

La pista limpia y su manifiesto se escriben en `material/narrator.wav` y `material/narrator.json`. Los intentos y recibos del host quedan en `runtime/narrator-attempts/`. Solo se reutiliza una generación íntegra del mismo pedido y perfil; un intento incierto requiere diagnóstico y no se borra para forzar otra ejecución. Una falla conserva el guion y muestra su causa en el pedido, sin cambiar de voz automáticamente.

Montaje conserva todos los IDs de bloques del manifiesto exactamente una vez en la EDL final; puede reordenarlos sin omitir, duplicar ni recortar palabras. El host contrasta límites originales, duraciones y el PCM de la fuente autorizada contra el stem final, permitiendo ganancias/limitación previstas. Así se evita presentar otra voz o una canción como si fueran la locución generada. Los tiempos de subtítulos se actualizan junto con la EDL y no se heredan de una voz anterior.

Aplicar [Revisión de entregas](REVISION-DE-ENTREGAS.md): duración explícita con tolerancia de un cuadro/50 ms, `QA.audio_mix` con stems/EDL/manifiesto, auditoría local del AAC y revisión acústica efectivamente realizada. Solo en modo `narrator` el host exige regiones de narración que cubran al menos el 70% del reloj y presencia hasta su tramo final desde el 90%, con la pausa final documentada que admite el auditor. No imponer ese mínimo a voz aportada ni rellenar con silencio, acelerar o agregar frases vacías para pasar una medición. La música seleccionada para el pedido se incorpora después de cerrar la voz y el montaje.

Buscar primero herramientas y modelos locales ya existentes para la revisión. Un motor de síntesis o un transcriptor no aporta por sí mismo comprensión acústica. Una escucha pendiente mantiene pendiente la entrega; la automatización del portal no permite declararla realizada sin evidencia.

En el formulario, «La voz de tu reel» permite elegir «Usar mi material» o «Voz de locutor». La selección se conserva en el borrador y en el pedido enviado; también se muestra al consultar sus detalles. Los pedidos anteriores conservan `auto` y una actualización del portal no cambia sus voces ni reabre entregas.

El formulario no publica una muestra de voz: las muestras, la grabación de referencia y el material original del homenaje permanecen locales conforme a AGENTS.md. La generación breve de `runtime/narrator-preview-20261123/` sirve como evidencia local del perfil. La comprobación de hashes y duración no sustituye la revisión auditiva de naturalidad ni acredita que una mezcla final contenga la voz completa.
