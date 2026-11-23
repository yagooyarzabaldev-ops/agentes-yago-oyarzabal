# Reel visual del portal

`render.py` produce una recreación rotulada de 15 segundos desde diez imágenes suministradas. Conserva 45 frames por imagen y cinco tarjetas de texto de 90 frames. Anima trazos, nodos, scan y máscaras independientemente de la cámara. No genera imágenes, voz ni actividad falsa de herramientas, ni publica archivos.

```powershell
. ./scripts/activar-herramientas.ps1
python scripts/reel_portal/render.py --plan-only
python -m marketing.telemetry run --agent 09-montaje --skill editar-reels-Codex --task "Montaje del reel visual del portal" -- python scripts/reel_portal/render.py
```

Por defecto lee `entregas/portal-agentes-15s-20261123/assets/01.png` a `10.png` y escribe `output/` de esa entrega; `--assets` y `--output` permiten otra pieza. Rechaza fuentes faltantes, alias con los mismos bytes y sobrescritura de un reel existente. Los originales se cuentan por separado del motion generado.

La imagen se cierra en `montage_without_music.mp4`, sin audio. Después se incorpora el track autorizado de Yago continuamente desde cero, sin loops, EDL ni cambios de tempo, con fade de 0,3 s al final y sonoridad medida. Al no existir voz, no se inventa una pista de narración ni se aplica sidechain.

El paquete incluye MP4, guion, captions SRT (textos editoriales, no transcripción), portada, copy, plan, procedencia y QA. FFprobe, decodificación completa, hashes del stream de imagen, LUFS/pico y detección de negro/congelado/silencio verifican aspectos técnicos. `contacto.jpg` y los diez fotogramas provienen del export. QA deja revisión visual y escucha pendientes hasta que se realicen; la generación del archivo no acredita esas revisiones.

El render aplica la skill `editar-reels-Codex` con las instrucciones actuales del proyecto: estética vigente, excepción de 15 s solicitada, recreación explícita, sin voz/cámara y sin aprobaciones humanas. Sus prescripciones históricas de voz sintética, cobalto dominante o reproducción real de una oficina no se trasladan a esta pieza.
