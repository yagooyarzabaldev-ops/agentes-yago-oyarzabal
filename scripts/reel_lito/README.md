# Montaje de Lito Acosta con audio conservado

Este exportador recompone la imagen a partir de un plan privado y copia el AAC
del video actual sin recortarlo, normalizarlo ni volver a codificarlo. El pedido
de conservar ese audio prevalece sobre la música predeterminada del perfil de
marketing. Los originales y las entregas anteriores permanecen intactos.

La fuente identificada para la revisión V18 es la entrega V17 de Lito Acosta:
116,566667 segundos, 3497 fotogramas a 30 fps y formato vertical 1080×1920.
Las rutas del material, su selección y la procedencia pertenecen al plan local;
no se incorporan grabaciones ni archivos de actividad a Git.

## Contrato

`film.py` expone `Film(plan_path, width=1080)`, `render(t)` y `close()`. Cada frame
debe ser un array BGR `uint8` con el tamaño solicitado. El compositor recibe los
tiempos del montaje completo. El plan incluye `duration`, `fps`, `total_frames`,
`audio_source` y `subtitle_ass`; las fuentes audiovisuales usan rutas absolutas.
El programa valida duración y cantidad de frames antes del render.

`render.py` genera directamente a 1080×1920 y 30 fps, en partes de hasta 450
fotogramas, con un máximo de dos procesos y un hilo por codificador. Libass recibe
los tiempos globales antes de reiniciar el PTS de cada parte. Los subtítulos se
copian a una ruta de trabajo sencilla para no depender del escape de rutas Windows.

La reanudación comprueba la huella del plan, compositor, exportador, subtítulos,
fuente de audio y archivos referenciados, además del SHA256 y metadatos de cada
parte. Cada conjunto de entradas tiene una carpeta distinta. Un MP4 de salida
existente solo se reutiliza cuando su huella y el manifiesto terminado coinciden;
en cualquier otro caso se conserva y se solicita una ruta nueva.

La unión final utiliza `-map 0:v:0 -map 1:a:0 -c copy`, sin `-t` ni `-shortest`.
El informe de render acredita creación y metadatos, pero la identidad de los
paquetes de audio y su temporización se comprueba posteriormente con la revisión
independiente. No declara escucha ni aprobación visual.

## Ejecución

Desde la raíz del repositorio, activar las herramientas del equipo e instrumentar
la producción real:

```powershell
. ./scripts/activar-herramientas.ps1
python -m marketing.telemetry run --agent 09-montaje --task "Renderizar nuevo montaje de Lito Acosta" -- python scripts/reel_lito/render.py --plan runtime/lito-acosta-v18/plan.json --work runtime/lito-acosta-v18/render --output entregas/lito-acosta-v18/Lito_Acosta_V18.mp4
```

Para reanudar, repetir exactamente el comando. `--workers 1` limita la producción
a un único proceso. `--width` permite otra resolución vertical válida cuando se
busca expresamente una copia de revisión; no se reescala un render pequeño al final.

```powershell
python -m marketing.telemetry run --agent 09-montaje --task "Renderizar copia de revisión de Lito Acosta" -- python scripts/reel_lito/render.py --plan runtime/lito-acosta-v18/plan.json --work runtime/lito-acosta-v18/preview --output runtime/lito-acosta-v18/preview.mp4 --preview
python -m marketing.telemetry run --agent 09-montaje --task "Revisar cuadros del montaje de Lito Acosta" -- python scripts/reel_lito/render.py --plan runtime/lito-acosta-v18/plan.json --work runtime/lito-acosta-v18/revision --stills 0,6.5,23.5,64.5,94.1,112
```

`--preview` genera 540×960 a 15 fps. Cuando el montaje tiene un número impar de
frames, esa copia redondea su última imagen a la próxima duración de 1/15 s; el
audio se conserva íntegro. No sustituye el export final de 30 fps.
`--stills` entrega solo fotogramas del compositor, **sin los subtítulos de libass**;
los subtítulos y la mezcla de transiciones deben revisarse también en el MP4 real.

## Paquete de entrega

Conservar junto al MP4 los subtítulos de la fuente, portada, copy, plan y
procedencia de recursos, créditos y revisión independiente. La portada y el copy
solo usan el contenido previamente aprobado. La ceremonia hablada exige mantener
la correspondencia entre imagen y audio en sus 94,066667–101,566667 segundos.
El audio completo conserva su duración y posición; el montaje visual se adapta a él.

No ejecutar los exportadores históricos V16 sobre sus rutas originales. Tampoco
reutilizar su audio en lugar del AAC V17 seleccionado para esta revisión.

## Evidencia del export

`verify.py` compara el audio codificado, los paquetes con sus tiempos y las
muestras decodificadas. Ver `QA.md`. La salida conserva también la medición de
sonoridad existente sin tratarla como una solicitud de normalización.

`review_frames.py --plan PLAN.json --video FINAL.mp4 --output DIRECTORIO_NUEVO`
decodifica el MP4 completo y extrae un fotograma de cada escena, tres muestras de
cada transición, pares para comprobar movimiento y una muestra por segundo.
Guarda contactos y un manifiesto que vincula cada imagen de origen con su
aparición. Hay que inspeccionar los contactos: contar IDs o detectar diferencia
entre dos frames no demuestra por sí solo calidad visual ni movimiento natural.
La extracción tampoco acredita escucha o reproducción audiovisual completa.

El compositor conserva imágenes y filmaciones al tamaño final solicitado. Solo
la sombra desenfocada se calcula en una cuadrícula menor; las fotos no se
reescalan desde una copia de preview. Viñeta y textura se calculan con máscaras
cacheadas para evitar trabajo de coma flotante sobre cada píxel en cada frame.
Los recortes para render se declaran en `render_crop`; el campo histórico
`pixel_crop` describe cómo se preparó un archivo y nunca se aplica nuevamente.

Un fallo de render registra parte y timecode, cancela las demás partes y conserva
los parciales para diagnóstico. No modifica el material de origen ni crea una
entrega aparentemente terminada a partir de partes incompletas.
