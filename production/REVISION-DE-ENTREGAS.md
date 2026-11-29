# Revisión verificable de entregas

Este contrato une brief, montaje, mezcla, portada y revisión del archivo que se entrega. La selección expresa de cada pedido prevalece sobre los valores predeterminados del perfil. Se aplica a las nuevas entregas del portal; no certifica retrospectivamente videos ni publicaciones anteriores.

La entrega automática elimina una aprobación manual del cliente, pero conserva la obligación de terminar la revisión. Un MP4 renderizado, un ASR correcto o un reporte de niveles no habilitan por sí solos la entrega. Si falta una capacidad necesaria, conservar el paquete para corrección y declarar la limitación.

## Decisiones que se fijan antes de montar

- Registrar duración, modo de voz, fuente musical y requisitos visuales en el brief. Si el pedido fija 45 segundos, el export debe durar 45 segundos; la tolerancia técnica es `max(1/fps, 0.05)` segundos, 50 ms a 30 fps. No usar el margen histórico de un segundo o 5%, ni acelerar o amputar voz para entrar.
- Seleccionar gestos, acciones, cambios de toma y acercamientos que aporten al relato. Un acercamiento debe conservar al sujeto durante toda la toma; un crop correcto al inicio puede perderlo al final.
- Clasificar material observado como antes, proceso, resultado u otra función concreta, con fuente y rango original. Verificar dónde está el resultado real antes de escribir su rótulo. El mismo intervalo no puede acreditar a la vez antes y resultado, aunque se renombre el archivo o su ID.
- Traducir cada referencia aportada a decisiones de composición, ambiente, materiales, luz y movimiento, vinculadas a escenas. Explicar la adaptación de luminancia entre la referencia y el material real. Una etiqueta como «cálido y con contraste» no documenta esa aplicación.
- En montaje documental de grabaciones originales, declarar `visual_mode: documentary`. Revisar los tramos reales y conservar movimiento; no extraer diez cuadros para congelarlos y satisfacer un conteo de imágenes. La excepción documental no elimina variedad, calidad ni procedencia. El mínimo del perfil ilustrado sigue vigente cuando ese es el modo del pedido.
- Crear una miniatura representativa para cada reel. Debe corresponder a una escena real del export y ser legible en pequeño. Si el relato muestra antes y resultado, la portada muestra el resultado, nunca el antes rotulado como final.

## Herramientas y alcance de la revisión

Buscar primero herramientas, modelos y material locales ya instalados, consultando el inventario y rutas conocidas. No suponer que una herramienta falta por no estar en el primer entorno inspeccionado. No instalar, descargar modelos ni enviar audio a terceros como fallback automático. Los servicios externos conservan la autorización que corresponda al pedido.

Whisper/ASR reconoce palabras; TTS genera voz; separación de fuentes separa pistas; FFmpeg mide o decodifica. Ninguna de esas funciones acredita escucha. Un modelo que realmente recibe audio puede aportar revisión acústica, pero debe registrarse como `audio_model`, con su identidad, alcance y respuesta conservada. Una revisión humana se registra como `human_listening`. No declarar reproducción o escucha continua cuando solo se observaron muestras.

La revisión visual completa incluye transiciones y recorrido, además de muestras al inicio, medio y final de cada escena. La revisión acústica cubre todo el audio exportado: naturalidad, palabras completas, inteligibilidad frente al cantante, pausas, recuperación de música y continuidad en cortes. Registrar los rangos efectivamente revisados y los hallazgos. Corregir un defecto requiere volver a comprobar lo afectado.

## API del control de entrega

`marketing.delivery_review.validate_delivery_review(workspace, brief, qa, plan, metadata, video_sha256)` devuelve un recibo verificable o lanza `AppError`. El host obtiene `metadata` mediante FFprobe, decodifica completamente ambos streams y calcula el hash del MP4 antes de invocar la función. No acepta una duración de audio inferida de la duración del contenedor: video y audio deben tener inicio y duración medidos por separado, cubrir el mismo reloj y respetar el tiempo pedido.

El control comprueba integridad de archivos, cobertura temporal y coherencia de declaraciones. No infiere semántica de los píxeles ni demuestra por sí mismo la honestidad del revisor. Las anotaciones deben corresponder a una revisión efectivamente realizada; no completar campos ficticios para pasar el control.

`output/QA.json` conserva sus campos generales y añade:

```json
{
  "delivery_review": {
    "path": "output/revision-export.json",
    "sha256": "SHA256_REAL_DEL_DOCUMENTO"
  },
  "audio_mix": {
    "voice_stem_path": "output/audio/voz-final.wav",
    "music_stem_path": "output/audio/musica-final.wav",
    "voice_regions_path": "output/voz-edl.json",
    "music_manifest_path": "output/audio/procedencia-y-mezcla.json"
  }
}
```

Los valores `SHA256_REAL_...` de los ejemplos son marcadores de documentación, no huellas válidas. Todas las rutas de evidencia son relativas al workspace y todos los hashes son SHA256 reales de 64 caracteres hexadecimales. No usar rutas externas, enlaces simbólicos, archivos vacíos ni evidencias que cambiaron después de revisar.

El documento referido por `delivery_review` tiene:

| Campo | Contenido obligatorio |
| --- | --- |
| `schema_version` | `1` |
| `video_sha256` | Hash exacto de `output/reel.mp4` revisado |
| `plan_sha256` | Hash de los bytes de `output/plan.json` revisado |
| `visual` | Revisión visual completa y muestras por escena |
| `audio` | Revisión acústica completa |

Tanto `visual` como `audio` contienen `status: performed`, `reviewer`, `method` y `ranges`. Métodos visuales admitidos: `human_visual` y `model_vision`; métodos acústicos: `human_listening` y `audio_model`. `pending`, ASR, medidas de volumen o una hoja de contacto aislada no equivalen a revisión completa. Un registro pendiente puede guardarse como trabajo, pero el control no lo acepta para entrega.

Cada rango tiene esta forma; la unión de los rangos debe cubrir todo el export:

```json
{
  "start": 0,
  "end": 45,
  "observation": "Hallazgos concretos de este tramo realmente revisado",
  "evidence": {
    "path": "output/evidencia/revision-real.txt",
    "sha256": "SHA256_REAL_DEL_REGISTRO"
  }
}
```

`visual.scenes` contiene una entrada por cada ID de escena del plan:

```json
{
  "scene_id": "resultado-frente",
  "samples": [
    {"time": 34.033, "evidence": {"path": "output/evidencia/inicio.png", "sha256": "SHA256_REAL_INICIO"}},
    {"time": 35, "evidence": {"path": "output/evidencia/medio.png", "sha256": "SHA256_REAL_MEDIO"}},
    {"time": 35.967, "evidence": {"path": "output/evidencia/final.png", "sha256": "SHA256_REAL_FINAL"}}
  ],
  "subject_visible": true,
  "framing_observation": "Juicio real sobre seguimiento del sujeto y superposición de textos"
}
```

Los tiempos deben corresponder al inicio, medio y final de esa escena, dentro del reloj medido. Una observación de cara perdida o texto sobre el sujeto se devuelve a Montaje; no se transforma en `subject_visible: true` para cerrar el reporte.

`visual.thumbnail` vincula la miniatura exacta al contenido:

```json
{
  "evidence": {"path": "output/portada.png", "sha256": "SHA256_REAL_PORTADA"},
  "observation": "Juicio real de representatividad y lectura de esta portada",
  "representative": true,
  "source_scene_id": "resultado-frente"
}
```

Cambiar la portada invalida su revisión. En una historia que contiene roles `antes` y `resultado`, `source_scene_id` debe apuntar a `resultado`. No se exige inventar un resultado para temas que no cuentan una transformación.

## Plan documental y referencias

`plan.sources` asocia IDs con rutas originales; `source_roles` conserva la revisión de la función y el rango de cada material. Cada registro incluye `source_sha256`, una observación y un archivo de evidencia existente. Ejemplo de estructura:

```json
{
  "visual_mode": "documentary",
  "sources": {"toma-final": "material/toma-final.mp4"},
  "source_roles": [{
    "id": "resultado-verificado",
    "source": "toma-final",
    "source_sha256": "SHA256_REAL_ORIGINAL",
    "role": "resultado",
    "source_start": 100,
    "source_end": 110,
    "observation": "Qué demuestra que este tramo contiene el resultado terminado",
    "evidence": {"path": "output/evidencia/fuente-revisada.txt", "sha256": "SHA256_REAL_EVIDENCIA"}
  }],
  "scenes": [{
    "id": "resultado-frente",
    "start": 34,
    "end": 36,
    "source": "toma-final",
    "source_start": 102,
    "speed": 1,
    "role": "resultado",
    "source_role_id": "resultado-verificado"
  }]
}
```

Es un fragmento, no un plan completo: `scenes` debe cubrir todo el reloj. El rango consumido es `source_start + (end-start)*speed` y debe quedar dentro del original revisado. Para una foto se anota el intervalo `[0,0]`. Un hash compartido sigue siendo el mismo original aunque tenga distintos nombres. El rol observado y el rol de la escena deben coincidir. `documentary` debe ser coherente entre plan y QA.

Cada referencia aportada debe aparecer en `plan.reference_applications`:

```json
{
  "reference": "references/estilo.png",
  "scene_ids": ["resultado-frente"],
  "decisions": "Qué elementos concretos de composición, ambiente o movimiento se aplicaron",
  "lighting_adaptation": "Cómo se ajustó luz y luminancia al material real de esas escenas",
  "evidence": {"path": "output/evidencia/referencia-aplicada.txt", "sha256": "SHA256_REAL_EVIDENCIA"}
}
```

`reference` coincide con `url` de `brief.references`, con `source_url` de `brief.reference_images` o, si no hay URL, con su `path`. Una URL y su imagen descargada representan una misma referencia. La revisión conserva su relación con escenas existentes y con evidencia local. No confundir referencia estética con permiso de reutilización del archivo.

## Mezcla y cobertura de narración

`brief.music_selection` contiene `{path, sha256}` de la fuente musical exacta seleccionada para ese pedido. Una solicitud explícita de género, canción o fuente prevalece sobre el default; no sustituirla silenciosamente por otra música. Cuando la fuente requerida no está disponible, resolver el insumo o declarar la dependencia. Mantener la procedencia y el alcance de uso.

Agregar música únicamente tras cerrar voz, silencios y montaje. La fuente elegida comienza en cero, conserva velocidad original y permanece continua, sin recibir la EDL de voz ni de imagen. Si cambia voz o reloj, remezclar desde las fuentes separadas. Los stems finales de `QA.audio_mix` deben cubrir exactamente el reloj del export; el stem musical ya incluye su ducking y las ganancias finales, y el stem de voz conserva las muestras y tiempos de la locución montada.

El host ejecuta `scripts.musica_opciones.revisar_mezcla.audit_mix` sobre stems, EDL, fuente musical, manifiesto y AAC final. Guarda `output/audio-verification.json` con hashes y resultados; no confía en un `passed` escrito por el productor. Contrasta continuidad de la fuente, separación voz/música, presencia de voz y correspondencia del AAC con los stems, además de LUFS y pico del AAC.

Para `voice_mode: narrator`, el host habilita `require_narration_coverage`: las regiones de narración deben cubrir al menos el 70% del reloj y la voz debe alcanzar el tramo final, desde el 90% del video, o tener la pausa final documentada que acepta el auditor. Son guardas de ese modo, no una obligación de hablar sin pausas. La EDL debe reflejar voz real medida; rellenarla con silencio no sirve. No usar esos umbrales para acelerar el habla o añadir relleno.

La EDL del locutor conserva cada ID de bloque de `material/narrator.json` exactamente una vez; se permite reordenarlos, sin omitir ni duplicar bloques, y se verifican duración y límites de origen. El host aporta al auditor `narration_source_path` y `narration_manifest_path` de la generación autorizada. La comparación del PCM original con el stem definitivo permite las ganancias/limitación previstas y detecta sustitución por otra voz, canción o audio ajeno. Ese contraste de identidad tampoco equivale a escucha.

Para `voice_mode: source`, se conservan la voz y pausas del material; no se impone ese mínimo global de cobertura o cierre. Sí se revisan regiones, señal y mezcla. Para `voice_mode: none`, no crear una pista de voz muda: `voice_stem_path` y `voice_regions_path` pueden quedar nulos y el host audita la música y el export sin exigir narración.

El manifiesto musical conserva huella de fuente, `music_edit` con inicio 0, velocidad 1, ningún loop/corte interno, duración final y fade declarado. Las regiones de voz se refieren al reloj definitivo. Si hay cantante en la música, comprobar su competencia con el locutor por frase; una normalización global o una buena transcripción no acreditan un balance cómodo. La aprobación acústica sigue siendo independiente del auditor técnico.

## Recibo y responsabilidad del cierre

El control devuelve `gate_version: 1`, `passed: true`, `video_sha256`, `video_duration_seconds`, `audio_duration_seconds`, `visual_review: performed`, `listening_review: performed`, `review_sha256`, `scene_count`, `references_checked: true`, `reference_count`, `thumbnail_sha256` y `thumbnail_review: performed`. El worker conserva el recibo como `delivery_review`; el puente lo transporta bajo `quality.deliveryReview`. No sustituirlo por un booleano manual.

Cambiar MP4, plan, roles, crops, fuentes, evidencia o portada invalida la revisión correspondiente. Una corrección exclusivamente visual puede conservar el AAC si se comprueba igualdad de paquetes; la revisión final debe vincularse al nuevo hash de export y explicar la evidencia acústica conservada. No volver a transcribir por rutina un AAC idéntico ni atribuirle una escucha que nunca ocurrió.

Gerencia integra el cierre; Guion conserva duración y sentido; Referencias y Dirección visual verifican originales, aplicación y encuadres; Voz y Montaje mantienen EDL, palabras y subtítulos; Música entrega stems y procedencia; Portada/Copy reflejan el reel; Calidad registra alcance real, bloqueantes y su resolución. La autorización de entrega del portal no autoriza una publicación en redes.

## Revisor automático del host

Cuando el operador habilita expresamente la integración, `marketing.perceptual_review` puede completar la revisión pendiente: envía el audio íntegro decodificado del AAC a un modelo con entrada acústica y la secuencia de todos los fotogramas, ordenados y sin reducción de fps, a un modelo de visión. Añade muestras grandes por escena y portada. El registro declara `audio_model` y `model_vision`; no afirma escucha humana ni reproducción visual humana en tiempo real.

Cada llamada conserva previamente una intención durable, identifica sus insumos por hash y guarda la respuesta real, modelo y consumo. El juicio debe incluir cobertura completa, observaciones y ausencia de defectos bloqueantes; un rechazo, evidencia insuficiente, JSON incompleto o respuesta incierta mantiene la entrega detenida. No se completan resultados por defecto. La revisión se vincula al export exacto y vuelve a pasar todos los controles locales; no sustituye duración, procedencia, mezcla, portada ni coherencia documental.

Una edición posterior invalida las partes afectadas y requiere revisión del nuevo paquete. Los reportes anteriores se conservan. Las pruebas del código simulan las respuestas de modelos; las llamadas de producción se hacen únicamente con una integración habilitada y autorizada.
