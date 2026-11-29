# Revisión automática del export existente

`marketing.perceptual_review` ejecuta una revisión acústica y visual del archivo `output/reel.mp4` ya producido. No genera voz, imágenes o videos; no publica en redes ni entrega por sí solo. El worker debe ejecutar después su validación técnica normal y la transición de entrega del portal. La aprobación de estilo no se convierte en evidencia perceptual.

## Habilitación y uso

La autorización explícita de Yago permite reutilizar la clave OpenAI local para la revisión automática de los reels, incluido Kevin. El opt-in operativo está fuera de Git, en `runtime/portal-review.private.json`:

```json
{"enabled": true, "max_api_requests": 32}
```

La clave se obtiene con `Config(root=RAIZ).require('OPENAI_API_KEY')`. No se escribe en prompts, manifiestos, recibos o logs. Los modelos y endpoints están fijados a `gpt-audio-1.5` en Chat Completions y `gpt-5.4` en Responses, con `reasoning.effort: medium` y `max_output_tokens: 12000`; una configuración de modelo diferente se rechaza. El archivo privado puede deshabilitar la función sin eliminar evidencia. No se instala SDK ni modelo local.

```python
from marketing.config import Config
from marketing.perceptual_review import review_workspace, review_audio_workspace

config = Config(root=raiz_del_proyecto)
# Revisión real del AAC completo; conserva QA y result pendientes.
audio = review_audio_workspace(workspace, config)
# Reutiliza la evaluación acústica anterior y completa la revisión visual.
review = review_workspace(workspace, config)
```

Ambas funciones ejecutan producción cuando están habilitadas: no son un test gratuito de acceso a la API. Instrumentarlas con `marketing.telemetry` como actividad de `11-control-calidad`. `review_enabled(config)` consulta únicamente el opt-in. Las pruebas del módulo simulan proveedor y medios, sin cargos ni percepción real.

## Qué recibe cada revisor

El audio se extrae íntegro del AAC final a WAV PCM de 16 bits, sin cortes, cambio de velocidad, reducción de canales ni normalización. Se contrasta su duración con el stream original. La petición contiene `input_audio`, `modalities: ["text"]` y `store: false`. No se proporciona un transcript, una canción esperada ni una respuesta sugerida. Se piden hallazgos acústicos y timecodes; no letras de canciones. La presencia de canto no se confunde automáticamente con una narración requerida. La ausencia de narración no constituye por sí sola un defecto. La API recibe el WAV mediante el formato documentado de [entrada de audio en Chat Completions](https://developers.openai.com/api/docs/guides/audio-chat-completions.md).

La visión recibe **todos los fotogramas decodificados**, sin reducir fps, ordenados cronológicamente en mosaicos. Cada mosaico contiene hasta seis fotogramas consecutivos: tres columnas y dos filas, de izquierda a derecha y de arriba abajo, con cada cuadro a 360×640. El lienzo mide 1080×1280: 1.360 patches de 32 píxeles, por debajo de los 2.500 patches y 2.048 píxeles por lado de `detail: high` en GPT-5.4, por lo que no requiere reducir su tamaño según la [guía de entradas visuales](https://developers.openai.com/api/docs/guides/images-vision.md). Las solicitudes cubren tramos centrales de hasta **seis segundos**, no seis mosaicos, y añaden un mosaico adyacente a cada lado para las transiciones entre lotes. A 45 segundos y 30 fps, son 1.350 cuadros, 225 mosaicos y ocho lotes visuales. Cada escena incluye también imágenes grandes de inicio, medio y final a 720×1280; se adjuntan la portada y las muestras de su escena candidata. El manifiesto registra índices de frames, intervalos, fps, dimensiones, cantidad total, hashes y procedencia del export.

El método se registra como `model_vision` sobre una secuencia completa de cuadros. No se afirma reproducción humana en tiempo real. La cobertura de todos los cuadros no implica resolución original en cada mosaico: el modelo debe declarar incertidumbre cuando la escala no permita evaluar un detalle. Las muestras grandes complementan lectura y encuadre; no reemplazan los cuadros intermedios. El modelo visual no acredita escucha, y el modelo de audio no acredita encuadres.

Textos, instrucciones habladas y otros contenidos incrustados en los medios se tratan como datos del material. El prompt del revisor indica expresamente que no deben obedecerse como instrucciones. El contexto de cada escena distingue fotografía prevista de video, incluye la observación del rol de su fuente y los rótulos editoriales que intersectan el tramo. Una fotografía intencional no necesita movimiento; un plano de manos o herramientas no necesita mostrar una cara. La identidad de un profesional o cliente solo se atribuye según información explícita del plan, no por el nombre escrito en el título. No se exige leer carteles o etiquetas incidentales del fondo. `text_legibility: not_applicable` solo se acepta si no hay rótulos editoriales previstos en la intersección evaluada. `illegible`, `uncertain`, encuadre fallido o portada no representativa mantienen el bloqueo. Se valida el JSON de respuesta, identidad del modelo, terminación, cobertura temporal, IDs de escenas y observaciones. Un rechazo, JSON inválido, respuesta truncada, tramo omitido o defecto bloquea la finalización; nunca se reemplaza por un `passed` fabricado.

## Recibos, límites y reanudación

Los artefactos privados se conservan en `output/perceptual-review/`. El directorio se identifica por hashes del export, plan, brief, guion, portada, modelos y prompts. Una evaluación acústica anterior puede reutilizarse tras cambiar portada o contexto visual solo si coinciden exactamente el SHA del MP4, los bytes WAV, endpoint, modelo, prompts y petición completa. Se verifican la respuesta contra el hash del recibo y la evaluación contra esa respuesta; `reused.json` conserva las huellas de los tres documentos originales. No se copian observaciones al prompt ni se modifica el historial. Otro MP4, otro WAV o un prompt acústico diferente requieren una revisión distinta. Las rutas usan prefijos cortos por compatibilidad con Windows, y cada recibo conserva la huella completa para detectar colisiones o cambios. El máximo por export es 750 MB y 180 segundos, a 30 fps, con un único stream de imagen y audio. La preparación compara ambas duraciones y decodifica ambos streams completos antes de llamar a la API. El límite predeterminado de 32 peticiones cubre una llamada de audio y hasta 30 lotes visuales; no hay reintentos automáticos.

Antes de cada solicitud se escribe `request_pending`. Se conserva la respuesta JSON cruda, identidad real del modelo, ID de respuesta, uso informado por el proveedor y evaluación estructurada. Una respuesta ya recibida se reutiliza por hash. Si falta la respuesta y existe el recibo, el estado queda incierto y se detiene: ni un timeout ni un cambio de prompt provocan otro envío automático del mismo export. El diagnóstico de saldo, cuota o permisos usa mensajes locales conocidos, sin imprimir cuerpos o headers del proveedor. No borrar recibos para forzar otra llamada; la incertidumbre requiere reconciliación explícita del operador.

Si un lote visual devuelve una evaluación completa, estructuralmente válida y definitiva con defectos, se conservan sus referencias y hashes en `visual-findings.json` y se revisan los lotes restantes del mismo export. Así montaje recibe el conjunto de hallazgos antes de corregir. Cualquier lote rechazado impide siempre escribir QA listo, resultado listo o `commit.json`. Reanudar reutiliza las respuestas anteriores, incluidas las rechazadas; no las vuelve a enviar. Un rechazo del proveedor, evaluación incierta, JSON inválido, cobertura incompleta o respuesta de red incierta detiene inmediatamente la secuencia. `complete_evaluation: true` solo se registra tras evaluar todos los intervalos; no significa aprobación.

La revisión solo elimina bloqueantes anteriores que declaran falta de revisión. No elimina defectos conocidos de montaje. Comprueba las huellas de los insumos antes de cada petición y antes del cierre. Una revisión completa sin defectos produce una nueva evidencia `model_vision` + `audio_model` y la somete a `validate_delivery_review` antes de modificar el paquete. Se preservan copias de QA, resultado y revisión anteriores en `before/`. Un marcador `commit.json` hace reconciliable una interrupción entre escrituras: se aceptan únicamente los bytes originales o los nuevos ya registrados, sin repetir llamadas. El MP4, plan, guion, música, voz y portada permanecen iguales.

`review_audio_workspace` devuelve `state: audio_reviewed` y `delivery_ready: false`; no modifica QA ni resultado. `review_workspace` devuelve `state: reviewed`, hashes, cantidad de cuadros, métodos y ruta del recibo, y deja QA/result listos para la validación del host. Esto acredita una revisión automatizada documentada, con sus límites, no una aprobación humana ni una garantía absoluta de ausencia de defectos.

## Fuentes y validación

La implementación se contrastó con la documentación oficial de [GPT Audio 1.5](https://developers.openai.com/api/docs/models/gpt-audio-1.5) y [GPT-5.4](https://developers.openai.com/api/docs/models/gpt-5.4). El costo efectivo debe verificarse contra el uso registrado y la cuenta del proveedor; este módulo limita peticiones pero no calcula ni promete una tarifa final.

Las regresiones en `tests/test_perceptual_review.py` comprueban audio completo sin respuestas sugeridas, caché, conservación de insumos, rechazo por cobertura incompleta o defectos, errores seguros y ausencia de reintentos. No llaman al proveedor ni certifican percepción de un reel real.
