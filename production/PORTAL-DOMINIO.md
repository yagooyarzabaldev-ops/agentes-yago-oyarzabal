# Dominio del estudio de reels

Yago solicitó `reels.infiniteprocess.com.ar` como dirección del portal. Se vincula al **mismo proyecto de Sites** que conserva los pedidos y archivos existentes; no se crea otra aplicación ni se copia su base de datos.

## Conexión DNS

1. Consultar los servidores autoritativos de `infiniteprocess.com.ar` y localizar la cuenta que administra esa zona. El proveedor del hosting puede ser distinto del proveedor DNS.
   Revisar primero la conexión local existente utilizada por los otros servicios del dominio. Si hay una credencial autorizada de `cloudflared`, comprobar por API que pertenece a la zona correcta antes de solicitar otro acceso. Mantener su contenido en memoria y fuera de logs, comandos y Git.
2. Consultar los dominios vinculados al proyecto de Sites antes de agregar uno. Si `reels.infiniteprocess.com.ar` ya existe, continuar su validación sin crear un segundo vínculo.
3. Copiar el destino CNAME y los registros de validación devueltos por Sites. No inventar destinos ni reutilizar verificaciones de otro proyecto. Los valores concretos y el estado del despliegue se conservan localmente, fuera de Git.
4. Revisar los registros existentes del nombre exacto antes de escribir. Agregar únicamente el CNAME de `reels` y sus verificaciones. No cambiar los nameservers, el dominio raíz, correo, CRM ni otros subdominios.
5. Verificar la respuesta DNS autoritativa y solicitar a Sites una actualización del estado. El vínculo y el certificado deben figurar activos antes de presentar el dominio como publicado.
6. Abrir HTTPS sin excepciones de certificado y comprobar portada de la app, inicio de sesión y acceso a los pedidos de la cuenta. No enviar una producción real para probar la conexión.

## Aplicación y autenticación

El frontend usa rutas relativas para API, archivos, oficina e inicio de sesión. Se conserva la autenticación de Sites y la autorización del servidor por dueño del pedido. Un dominio personalizado no vuelve públicos los archivos privados.

El conector local puede seguir usando el origen de plataforma registrado en `runtime/portal.private.json`; agregar un dominio no exige rotar claves ni reiniciar una producción. Si se decide cambiar ese origen, comprobar acceso autenticado de lectura antes de alterar la configuración y conservar una recuperación reversible.

El código del Site se versiona en su repositorio independiente mediante el helper de Sites. El repositorio principal conserva el ejecutor, los contratos y esta guía. La publicación utiliza el commit exacto comprobado y su archivo de despliegue.

## Comprobación del 28/11/2026

El vínculo y el certificado del subdominio quedaron activos en Sites; HTTPS devolvió 200. El DNS autoritativo es Cloudflare. La zona visible en Ferozo conserva servidores Hostmar y no administra las respuestas públicas actuales. Se agregaron solamente los tres registros del subdominio y su validación. Estos estados deben volver a comprobarse antes de futuras operaciones.
