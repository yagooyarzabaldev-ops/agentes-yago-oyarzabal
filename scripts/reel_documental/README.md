# Montaje de grabaciones reales

`render.py` monta un plan explícito de clips y fotografías sin incorporar audio. No selecciona automáticamente los mejores momentos ni decide qué toma es el antes o el resultado.

Activar primero `scripts/activar-herramientas.ps1`. Ejecutar con `--plan RUTA_JSON --output-dir CARPETA_NUEVA`; `--validate-only` comprueba fuentes, orientación, encuadres, tiempos y subtítulos sin renderizar. Instrumentar la ejecución real con `marketing.telemetry`, usando el agente de montaje.

El JSON define `width`, `height`, `fps`, `background`, un diccionario `sources` de alias a rutas, `scenes` y `captions`. Cada escena declara `id`, `source`, `source_start`, `duration` de salida, `speed`, `role`, `mode`, `crop`, `title` y opcionalmente `pan_end`, `zoom_end` y `subtitle`. Los captions tienen `start`, `end` y `text`. Las rutas de fuentes, fondo, plan y salida deben ser absolutas. Los campos opcionales `maximum_duration_seconds` y `duration_seconds` comprueban el máximo pedido y la coincidencia del reloj declarado con las escenas.

- `portrait` llena el cuadro con el recorte del video. `ambient` conserva la proporción del recorte sobre el entorno gráfico. Alternar modos según la acción, sin imponer un marco idéntico a toda la pieza.
- `crop` es `[x,y,ancho,alto]` sobre la imagen ya orientada; `null` usa toda la fuente. `pan_end` desplaza el recorte durante la escena y `zoom_end` admite acercamientos progresivos de 1 a 1,35. Son movimientos digitales, no cámaras nuevas.
- Las fotos se orientan por EXIF y se conservan durante la escena. No convertir clips en fotos para satisfacer una cantidad: los gestos requieren entrada, acción y salida reales.
- `background` es una imagen original cuyo uso y procedencia debe registrar el plan. Una referencia de ambiente necesita una traducción visible de materiales, iluminación y profundidad; un cambio de color no acredita esa adaptación.
- `theme: "light"` conserva la luminosidad del fondo y usa títulos oscuros. Los subtítulos cambian de contraste al pasar del ambiente claro al retrato. `background_brightness` (−0,3 a0,3) y `background_saturation` (0 a2) permiten ajustar el entorno. Comparar con las paredes, luz y balance de color de la grabación: una referencia no justifica un ambiente oscuro si la pieza pide continuidad con tomas claras.

Antes de editar, identificar fuentes y timecodes de antes, proceso, interacción a cámara y resultado. Revisar explícitamente el final de las grabaciones. Una hoja de contacto orienta la búsqueda; la selección exige inspeccionar la secuencia. Conservar velocidad natural en gestos y resultado, usando cámara rápida cuando aporte al proceso.

Las duraciones de escena fijan un reloj de fotogramas. Distinguir máximo solicitado de duración objetivo; no rellenar hasta un máximo. Distribuir la narración y sus pausas sobre el arco completo y comprobar su cierre. Una vez cerrados imagen y voz, agregar la música pedida como pista separada continua y recalcular el sidechain. Una indicación musical expresa prevalece sobre el default.

El resultado incluye partes, ASS, copia del plan, logs y `render-manifest.json`. La decodificación, cantidad de cuadros y hashes son controles técnicos; `rendered_pending_review` no es una aprobación editorial ni auditiva. Revisar el export, sus reencuadres, transiciones, correspondencia de rótulos y mezcla antes de llamarlo entrega final.
