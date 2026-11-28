# Música autorizada desde el inicio

`usar_track.py` aplica el track privado seleccionado por el usuario desde su primera muestra decodificada hasta el final del video, a velocidad 1×. Conserva la voz suministrada y copia los paquetes del video; exporta audio AAC a 192 kb/s. No publica ni usa servicios externos.

Ejecutarlo como última etapa de mezcla, con los cortes de montaje, voz y silencios y la duración ya cerrados. `--voice` debe ser la voz limpia sin fondo musical; conservarla separada del master. Si luego cambia la línea de tiempo o la voz, preparar la nueva versión sin música y ejecutar otra mezcla desde el track original con la nueva voz. No cortar el MP4 final para aplicar esos cambios ni pasar su audio mezclado como `--voice`: eso genera saltos o duplica la música. El script crea el fragmento continuo y el sidechain, pero no puede acreditar por sí solo que el operador haya cerrado la edición ni que la voz aportada esté libre de música; Montaje y Calidad deben comprobarlo.

Activar primero las herramientas del proyecto:

```powershell
. ./scripts/activar-herramientas.ps1
python scripts/musica_opciones/usar_track.py --help
```

## Fuente predeterminada

Sin `--track`, lee `config/video-style.json` —o el archivo indicado con `--profile`— y exige:

- `music.mode = "user_track"`.
- `music.asset_path`, relativo a la raíz del repositorio o absoluto.
- `music.source_sha256`, coincidente con el archivo privado.

Si falta la fuente, cambia su hash o el perfil usa otro modo, termina con error. `--track RUTA` selecciona una fuente explícita para esa invocación. No modifica el perfil.

```powershell
python scripts/musica_opciones/usar_track.py `
  --voice content/material/voz.wav `
  --video entregas/version-anterior/video.mp4 `
  --output-dir entregas/nueva-version `
  --work-dir runtime/nueva-mezcla `
  --source-assets-dir entregas/version-anterior `
  --video-name video.mp4 `
  --rights-note "Fuente propia y uso autorizado por el usuario"
```

`--output-dir` y `--work-dir` deben estar vacíos o no existir. El primero contiene MP4, `musica/master.wav`, `musica/master.mp3` y procedencia. El segundo conserva extracto desde cero, voz alineada, música antes/después del ducking, envolvente y mediciones. Grabaciones y exports permanecen fuera de Git.

Para archivar una fuente explícita sin cambiar el original, añadir `--track RUTA_ORIGINAL --archive-track content/material/music/archivo.mp3`. La copia conserva exactamente los bytes y se verifica por SHA256; una copia existente con otro hash se rechaza.

Con `--source-assets-dir` se copian `portada.jpg`, `copy.txt`, `subtitulos.srt` y `subtitulos-renderizados.ass` sin cambios. Si existe `plan-y-procedencia.json`, conserva la planificación visual, reemplaza la información de audio actual y marca la música anterior como histórica.

## Mezcla y controles

La música recibe una ganancia constante para alcanzar el nivel previo al ducking, predeterminado en `--music-lufs -23.5`. No se ecualiza ni se rehace su timbre. El detector utiliza RMS de la voz por bloques de 10 ms, rodilla suave de 8 dB, ratio 2:1, ataque de 20 ms y recuperación de 280 ms. La reducción máxima es 6 dB y se interpola por muestra. Los argumentos correspondientes permiten ajustes explícitos; los rangos de ataque y recuperación se limitan a 15–25 ms y 220–320 ms.

Se mide la reducción real entre la música previa y posterior, separando ventanas con voz y pausas. El fade final predeterminado dura 0,4 segundos (`--fade-out`). El master apunta a −14 LUFS con margen de pico para el AAC; el export se rechaza si supera −2 dBTP o se aparta más de 0,8 LU del objetivo. Se verifica decodificación completa, fuentes intactas y hash de paquetes de video idéntico.

Para estabilizar la música dentro de una frase, `--hold-ms` mantiene durante 0–250 ms el máximo reciente del detector antes de recuperar. Solo modifica la envolvente de volumen: no desplaza muestras del track ni de la voz. El valor predeterminado 0 conserva la receta anterior. Un hold corto evita subir y bajar el fondo entre sílabas; las pausas más largas siguen recuperando. La procedencia registra el hold y la variación real de ganancia, además de la profundidad.

Cuando una canción con cantante compite con el locutor, `--voice-regions voz-edl.json --mastering voice-only` añade un piso de atenuación durante cada frase completa. El JSON admite una lista o un objeto con `blocks`, cada bloque con `start` y `end` en segundos de la **línea de tiempo final**; nunca usa `source_start` ni aplica cortes a la canción. Los bloques deben estar ordenados, sin solapamientos y dentro de la duración del video. El volumen anticipa la entrada 120 ms, sostiene el piso incluso entre sílabas y recupera en 300 ms, con rampas de medio coseno en dB. Las rampas cercanas se combinan por máximo, sin sumar reducciones.

`--region-minimum-db 12` fija el piso mínimo; `--region-maximum-db 18` evita silenciar casi por completo la canción por una respiración o una cola de sílaba. Cada bloque se calibra para buscar percentil 10 de al menos 10 dB y mediana de `--region-target-lead-db 14` de ventaja de voz en ventanas de 200 ms, paso de 100 ms, tanto en RMS completo como en energía espectral de 300–3400 Hz. El análisis de esa banda no ecualiza la música. La actividad se toma de la voz limpia normalizada: se excluyen ventanas por debajo de −32 dBFS; en la banda se excluyen además las inferiores a −42 dBFS. El informe conserva el número y tiempos de exclusiones y los mínimos observados. La última ventana se ancla al final del bloque; una frase menor a 200 ms se mide completa. Un bloque sin voz medible produce error. Si alcanzar los objetivos requiere superar el máximo de atenuación, se registra el objetivo pendiente y se conserva el candidato para revisión acústica, sin bajar más el tema. El máximo del sidechain habitual es independiente del piso de frase.

`--voice-lufs -18` aplica opcionalmente **una única ganancia constante** a la narración limpia antes del detector; si el margen no alcanza, la limita para no superar −3 dBTP. Registra el nivel objetivo, la ganancia y el nivel previsto. No cambia muestras de posición, silencios, velocidad ni tono. Sin esta opción la voz llega sin esa normalización. El control de picos de `voice-only`, si se activa, sigue siendo una etapa posterior separada.

Con regiones se conservan los stems finales y `separacion-voz-musica-final.json`, que incluye mediciones por bloque y ventana después del control de picos, manteniendo la referencia de actividad de la voz normalizada. `checks_passed` informa si cada bloque alcanza percentil 10 ≥10 dB y mediana ≥14 dB (o el objetivo indicado); los mínimos aislados se registran sin volverlos una condición absoluta. Esta comparación cuantitativa no acredita escucha, inteligibilidad ni música reconocible: el archivo final todavía requiere revisión auditiva completa. Sin `--voice-regions` se mantiene la receta anterior, sin piso por frases ni esta medición adicional.

`--mastering fixed-limiter` utiliza una ganancia constante calculada por LUFS y limita únicamente los picos con sobremuestreo a 192 kHz, techo de −2,8 dB, ataque de 5 ms y release de 80 ms. Desactiva el auto-level y compensa la latencia del limitador. El modo histórico `--mastering loudnorm` conserva la receta anterior; aunque solicita normalización lineal, FFmpeg puede pasar a dinámica si no hay margen de pico suficiente. La revisión debe medir también la ganancia master/mezcla y el offset final.

En la corrección musical de V4, la pista anterior ya era continua desde cero; se midieron cambios rápidos de ganancia en el sidechain y en el master. La nueva receta usa `--hold-ms 180 --max-reduction-db 4.5 --threshold-db -27 --ratio 1.8 --knee-db 10 --attack-ms 25 --release-ms 320 --mastering fixed-limiter`, conservando tempo, timbre, imagen y narración. Esto describe una modificación verificable de mezcla, no una escucha ni un diagnóstico perceptual.

La revisión focal posterior encontró otra caída alrededor de 21,38 s: un pico de voz activaba el limitador del bus y bajaba también el fondo. El modo `--mastering voice-only --mix-gain-db 2.05 --voice-peak-db -5.2` mueve ese control de picos **a la pista de voz antes de sumar la música**. Mantiene compensación de latencia, auto-level desactivado y la misma envolvente suave de sidechain. Después de la suma no hay limitador, compresor ni normalizador dinámico: solo una atenuación constante, si hace falta, para reservar margen de pico.

Ese modo conserva `voz_limitada_antes_suma.wav`, `voz_final.wav`, `musica_final.wav` y `suma_lineal_pre_ganancia_final.wav`. La prueba comprueba que los picos de voz no añadan modulación al stem musical y que el master sea la suma lineal de los stems. −14 LUFS es un objetivo orientativo; se admite −18 a −13 LUFS en el AAC y se exige pico menor a −2 dBTP, sin forzar volumen mediante dinámica conjunta. Registrar el nivel alcanzado. Los modos anteriores permanecen disponibles para reproducir su historial; no constituyen una aprobación de escucha.

Si el track no alcanza o la voz excede el video, termina antes de producir: no crea loops, saltos, cambios de velocidad ni truncamientos de narración. Las mediciones no reemplazan escuchar claridad, recuperación y posibles bombeos.

Pruebas específicas:

```powershell
python -m unittest discover -s tests -p test_music_track.py -v
```

Las recetas `componer.py`, `comparar.py`, `revisar.py` y `bigbeat.py` conservan las exploraciones anteriores. `analizar_referencia.py` sirve para medir un fragmento local completo sin convertirlo en un sample. Su existencia no modifica la fuente predeterminada seleccionada en el perfil.

## Auditoría reutilizable del export

`revisar_mezcla.py` audita **los stems definitivos y el AAC que realmente se entregará**. Es local, de solo lectura y no usa APIs, modelos ni reproducción. Devuelve `passed`, `blockers`, `warnings`, `checks`, hashes de todas las entradas y `perceptual_listening: false`. Un resultado técnico aprobado no acredita escucha, contenido hablado, género musical ni naturalidad.

El worker puede importar desde la raíz del proyecto:

```python
from scripts.musica_opciones.revisar_mezcla import audit_mix

review = audit_mix(
    voice_path=voice_stem_path,
    music_path=music_stem_path,
    export_path=final_mp4_path,
    voice_regions_path=voice_edl_path,
    music_source_path=original_track_path,
    music_manifest_path=mix_manifest_path,
    policy={"require_narration_coverage": voice_mode == "narrator"},
    narration_source_path=authorized_narrator_wav if voice_mode == "narrator" else None,
    narration_manifest_path=authorized_narrator_json if voice_mode == "narrator" else None,
)
# Guardar review en el paquete y bloquear la entrega si not review["passed"].
```

En `voice_mode == "none"`, pasar `voice_path=None` y `voice_regions_path=None`, con `require_narration_coverage=False`. No crear un WAV de voz ficticio. La continuidad musical, identidad de fuente, suma de stems, AAC y niveles siguen revisándose. Una voz real de cámara puede desactivar el requisito editorial de cobertura, pero mantiene controles de presencia dentro de sus regiones y de separación musical.

Para locutor generado por el host, pasar **ambos** `narration_source_path` y `narration_manifest_path`, apuntando al WAV y `narrator.json` originales protegidos por el recibo del host. La función independiente `validate_authorized_narration(...)` comprueba que el stem final use todos los IDs del original una única vez. Admite reordenar bloques e insertar pausas; toma `start_seconds/end_seconds` del manifest autorizado y exige que cada bloque conserve exactamente su cantidad de muestras. Si la EDL declara `source_start/source_end`, deben coincidir con esos intervalos; velocidad debe ser 1. No confundir conservar el archivo original con haberlo usado en el export.

Además compara el PCM de cada bloque contra su fuente en el mismo reloj: ventanas de 5 ms, ajuste de ganancia positiva lineal, correlación ≥0,985 y error relativo ≤0,15; tolera hasta 1% de ventanas fuera de esos márgenes, pero ningún tramo de 20 ms. Esto permite la ganancia y el control suave de picos, comprobados con un limitador local real. No alinea, estira ni busca otro fragmento para pasar. Registra señal fuera de las regiones autorizadas, con margen de 5 ms para el filtro de remuestreo. Estos márgenes son tolerancias de procesamiento, no prueba de pronunciación ni escucha. La CLI incorpora `--narration-source` y `--narration-manifest`. El worker debe vincular esas entradas al recibo original del narrador; las opciones siguen siendo opcionales para voces aportadas por el usuario y piezas sin voz.

Controles y evidencia:

- **Narrador presente:** las regiones del EDL deben cubrir al menos 70% del reloj y la voz detectada debe llegar al último 90%. No basta extender una región sobre silencio: se mide presencia cada 50 ms y actividad dentro de cada bloque. Una pausa final excepcional debe declararse en el EDL como `intentional_pauses: [{"start": 42, "end": 45, "reason": "Sostener el resultado final"}]`, sin solaparse con regiones de voz y cubriendo la cola después de la narración real. Esa excepción al cierre no reduce el requisito de cobertura.
- **Voz frente a música:** ventanas de 200 ms sobre los stems finales; puerta de −32 dBFS y puerta adicional de −42 dBFS para la banda 300–3400 Hz. Se exigen p10 ≥10 dB y mediana ≥14 dB por bloque, en banda completa y de voz. Se conservan exclusiones y mínimos aislados. Es evidencia de señal, no un diagnóstico de inteligibilidad.
- **Música continua:** exige hash del original y declaraciones coherentes de inicio 0, velocidad 1, ausencia de loops, cortes y EQ, además de duración. Contrasta también cada 20 ms del stem con el prefijo del original en el mismo reloj. Solo permite una ganancia escalar positiva que evoluciona suavemente; no busca otro offset para hacer coincidir un corte. Las zonas silenciosas o pasajes exactamente repetidos del original no permiten determinar un origen único, y el informe lo declara.
- **Mezcla que corresponde al export:** compara directamente el AAC decodificado con voz + música, sin corregir tiempos o ganancia. Mide error, correlación y cambio de volumen por ventanas de 200 ms. Tolera pérdida de compresión y padding final inaudible; bloquea truncamientos, otra mezcla, cambios de volumen importantes y tramos ausentes. Este control requiere stems finales de una suma lineal: un master que agregó dinámica de bus después de guardar los stems necesita volver a exportar sus stems correspondientes.
- **AAC real:** mide LUFS y pico verdadero del archivo entregado, con rango predeterminado de −18 a −13 LUFS y pico inferior a −2 dBTP. Verifica duración contra el reloj del MP4 y revalida hashes al terminar. Un AAC sin video se admite para pruebas locales, con advertencia explícita.

Los umbrales están en `DEFAULT_POLICY`; `policy` admite reemplazos explícitos de esas claves y rechaza claves desconocidas o valores inválidos. Una excepción editorial debe quedar en la política guardada en el informe. Nunca convertir falta de entrada, lectura fallida o evidencia insuficiente en aprobación.

CLI equivalente (no sobrescribe informes):

```powershell
python scripts/musica_opciones/revisar_mezcla.py `
  --voice runtime/mezcla/voz_final.wav `
  --music runtime/mezcla/musica_final.wav `
  --export entregas/version/video.mp4 `
  --voice-regions entregas/version/voz-edl.json `
  --music-source content/material/music/track-original.mp3 `
  --music-manifest entregas/version/musica/procedencia-y-mezcla.json `
  --report entregas/version/audio-verification.json
```

La salida es 0 cuando pasan los controles técnicos y 2 cuando hay bloqueantes; `--policy archivo.json` permite los ajustes explícitos. Las pruebas `test_audio_review.py` usan señales sintéticas, WAV y AAC locales, sin generar videos. Comprueban narración que termina a mitad, EDL inflado, pausa final explícita, música tapando voz, pista desplazada o repetida, mezcla distinta en AAC y modo sin voz.
