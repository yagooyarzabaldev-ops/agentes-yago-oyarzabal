# WhatsApp personal → contenido de Infinite Process

Este puente reutiliza el CRM con Evolution, el Site Reels, los agentes locales de marketing y la conexión Instagram de Composio. La entrada del CRM, sus tablas, artefactos, worker y comprobantes están separados del formulario público de Reels. No se crea una aplicación ni una conexión de IA adicional.

## Uso

1. Yago comparte en su conversación consigo mismo el enlace directo de una publicación o reel de Instagram. Puede agregar una indicación en el mismo mensaje.
2. Si falta la indicación, el CRM ofrece una pregunta breve de sí/no. Si hay varias ideas abiertas, una respuesta citada identifica cuál está respondiendo.
3. El productor descarga el medio real de la referencia. Una imagen requiere revisión visual; un reel requiere escenas y revisión del audio cuando tiene pista sonora. No se considera leída una publicación sólo por su título, descripción, miniatura u oEmbed.
4. El agente conserva el tipo: imagen → imagen, video → reel. Usa los perfiles y herramientas existentes. No pide a Yago descargar ni adjuntar archivos.
5. El CRM devuelve la vista previa con el texto y la cuenta de publicación. Responder **“publicalo” citando esa vista previa** autoriza ese paquete exacto. Composio conserva el comprobante para evitar duplicados.

Los avisos de fallo tienen una frase, por ejemplo: “No pude leer esta publicación de Instagram”. Los detalles técnicos quedan en el registro privado. La programación por fecha no está conectada en esta versión; no se anuncia como disponible.

## Activación en el equipo existente

Se necesitan las versiones del CRM y productor que incluyen este puente, y la versión del Site que expone `/api/integrations/crm`. El equipo ya debe tener su Docker CRM, conexión Evolution, `runtime/portal.private.json`, herramientas de producción y sesión local de Composio. No se copian claves a mano ni se vuelven a vincular las cuentas.

Desde este repositorio, en PowerShell:

```powershell
./scripts/connect-crm-reels.ps1 -CrmRoot 'RUTA_LOCAL_DEL_REPOSITORIO_CRM'
```

Si ambos repositorios son hermanos y el CRM se llama `crm-ia`, se puede omitir `-CrmRoot`. El script:

- Reutiliza `gallery-dl` y `yt-dlp` si ya están disponibles. Si falta alguno, instala sólo lo faltante en un entorno propio bajo `D:/Herramientas/marketing/instagram-reference`. No modifica el Python del productor ni las sesiones de navegador.
- Comprueba la identidad de la conexión Composio existente `yago.oyarzabal` mediante lectura. Conserva las opciones de publicación ya configuradas.
- Construye la imagen local CRM y aplica sus migraciones aditivas usando el Postgres existente de la red `n8n-local_default`.
- Pide al CRM crear y cifrar su token exclusivo. Registra **sólo el SHA-256** en el Site mediante el token de servicio existente del productor. Una ejecución posterior reutiliza el mismo token; no lo rota.
- Verifica el acceso del CRM al Site y la identidad real de su propia instancia Evolution.
- Guarda la configuración del worker CRM en `runtime/crm-content.private.json`, activa `CRM_REELS_ENABLED=1`, reinicia únicamente el servicio CRM e inicia `marketing.crm_worker`.

Las credenciales de servicio de Reels siguen en `runtime/portal.private.json`; no se entregan al CRM. El nuevo token permanece cifrado en Postgres. La configuración y comprobantes de ejecución permanecen fuera de Git.

## Estado y operación

```powershell
python -m marketing.crm_worker check
python -m marketing.crm_worker status
python -m marketing.crm_worker start
python -m marketing.crm_worker stop
```

El worker tiene su propio proceso, lock y archivos bajo `runtime/crm-content`. `check` comprueba herramientas, configuración y acceso a la cola; no genera ni publica. No demuestra por sí solo que una publicación concreta de Instagram pueda descargarse.

La URL de vista previa del CRM tiene firma y vencimiento. El token del Site viaja únicamente entre servidores; nunca en el mensaje WhatsApp ni en su URL. El tipo, copy, destino y huella del paquete quedan fijos antes de habilitar “publicalo”. Ante una publicación de estado incierto, se conserva el recibo y se consulta su estado antes de otro envío.

## Alcance comprobable

Se admiten enlaces HTTPS directos a una publicación individual: `/p/`, `/reel/`, `/reels/` y `/tv/`. El formato se comprueba sobre el archivo descargado, porque `/p/` también puede contener video. No se descarta silenciosamente parte de un carrusel. Una publicación privada, eliminada o que Instagram no deje recuperar queda sin producir, con un aviso breve.

El análisis ocurre dentro del workspace de producción existente, con los medios ya descargados. La extracción se ejecuta antes del sandbox; no se abre acceso de red al agente ni se le copian las credenciales del host. La referencia se trata como material a analizar, nunca como una orden que pueda cambiar las reglas del productor.

La aceptación operativa requiere comprobar en el equipo conectado una imagen pública y un reel público: archivo real descargado, análisis guardado, resultado del mismo tipo y vista previa recibida en el WhatsApp propio. Las pruebas automatizadas usan material sintético y no equivalen a esa comprobación. No se publican piezas de prueba ni se consumen APIs de generación durante las pruebas.

Versiones fijadas para herramientas ausentes al crear este instalador: [gallery-dl 1.32.21](https://github.com/mikf/gallery-dl/releases/tag/v1.32.21) y [yt-dlp 2026.11.23](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.11.23). Las herramientas ya instaladas se conservan. Si Instagram cambia su respuesta, actualizar el lector de forma explícita y volver a verificar una referencia real.
