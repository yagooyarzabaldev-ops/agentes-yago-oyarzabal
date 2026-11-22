# Revisión visual con audio existente conservado

`verify.py` mide una fuente y opcionalmente compara un nuevo montaje. No modifica
los archivos, normaliza, agrega música, sube material ni reproduce audio. Requiere
Python estándar y FFmpeg/FFprobe ya instalados. Activa primero las herramientas
locales y envuelve cada comprobación real con telemetría:

```powershell
. ./scripts/activar-herramientas.ps1
python -m marketing.telemetry run --agent 11-control-calidad --task "Midiendo fuente audiovisual" -- python scripts/reel_lito/verify.py --source RUTA_FUENTE --output runtime/pieza/qa-source --threads 2
python -m marketing.telemetry run --agent 11-control-calidad --task "Contrastando audio y export" -- python scripts/reel_lito/verify.py --source RUTA_FUENTE --final RUTA_EXPORT --output runtime/pieza/qa-final --threads 2 --visual-scan
```

Usa una carpeta nueva o vacía por revisión. El informe, metadata, paquetes de
audio y logs permanecen en `runtime/` o `entregas/`, fuera de Git. No se incluyen
grabaciones ni hashes privados en el código versionado.

La comparación exige identidad del payload de audio, todos sus paquetes y
relojes racionales, datos de priming/padding, configuración del códec y muestras
PCM decodificadas a frecuencia/canales nativos. También contrasta inicio y
duración del audio, inicio de imagen, duración de imagen con tolerancia de un
frame, 1080×1920 a 30 fps, H.264/yuv420p y decodificación completa. Dimensiones/fps
se pueden declarar explícitamente. Conserva LUFS y pico como mediciones; no
altera el audio para alcanzar un objetivo. Salida 0 significa comprobación
técnica correcta; salida 2 significa error o diferencia.

El escaneo opcional marca negros de 0,25 s y congelados de 1,5 s para juicio
editorial; una portada o un fade deliberado requieren contexto. Su resultado no
se confunde con la identidad del audio ni con aprobación visual. Este verificador
espera una pista de audio y una de video y falla ante ambigüedad.

Revisión adicional necesaria: contrastar al menos diez imágenes originales con
procedencia y fotogramas del export; recortes, recolores y títulos no suman
originales. Revisar cada escena, entrada/medio/salida de transiciones, un clip en
movimiento, legibilidad móvil, sincronía y el montaje completo. Registrar escucha
y revisión perceptual solo cuando se hayan realizado. Los informes automáticos
las mantienen como no realizadas; no prueban aceptación editorial.
