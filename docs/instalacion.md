# Instalación

## Requisitos
- Docker o Podman con Docker Compose 2.24 o posterior.
- Memoria: 2 GB de base y hasta 3 GB por documento en proceso, en el peor caso.
- Un proxy que ponga el HTTPS.
- Acceso desde los contenedores a Active Directory (LDAPS o StartTLS; sin cifrar solo como último recurso) y a LiteLLM.

## Configuración
```sh
desplegar/generar_env.sh     # crea .env con secretos aleatorios
```
Completa `.env` con los valores de [.env.example](../.env.example):

| Variable | Significado |
|---|---|
| `DEBUG` | `0` fuera de desarrollo. Obliga a HTTPS y a definir los secretos |
| `SECRET_KEY` | Firma las sesiones. Cambiarla las cierra todas |
| `CLAVE_MAESTRA` | Cifra las contraseñas guardadas (LDAP y LLM). **Guárdala también fuera de este equipo**: sin ella hay que volver a introducirlas |
| `POSTGRES_PASSWORD` | Contraseña de la base de datos. Se fija al crearla |
| `ALLOWED_HOSTS` | Nombres por los que se accede, separados por comas. Incluye solo los reales |
| `CSRF_TRUSTED_ORIGINS` | Los mismos con `https://` y, si no es el 443, el puerto |
| `PROXY_HTTPS` | `1` si el proxy fija siempre `X-Forwarded-Proto` |
| `NUM_PROXIES` | Proxies que añaden `X-Forwarded-For`. Con un valor mayor que el real, la IP se podría falsear |
| `HSTS_SEGUNDOS` | Por defecto un año. `0` lo desactiva |
| `WORKER_CONCURRENCIA` | Documentos en OCR a la vez; cada uno usa un núcleo |
| `WORKER_LLM_CONCURRENCIA` | Análisis en curso o en espera. El límite de llamadas se fija en la aplicación |
| `PUERTO` | Puerto local de `web`, solo en `127.0.0.1` |

## Arranque
```sh
docker compose up --build --detach --wait web worker worker-llm
docker compose exec web python manage.py crear_cuenta_emergencia NOMBRE
```
La cuenta local permite entrar si Active Directory no está disponible o mal configurado. Usa una contraseña larga y guárdala.

Después, en la aplicación: **Active Directory**, **LLM**, **Límites**, **Conservación** y, si hay entrada automática, **API**.

## Proxy
Debe **fijar** estas cabeceras, descartando las que envíe el cliente, y admitir el tamaño máximo de ZIP configurado:
- `X-Forwarded-Proto: https`
- `X-Forwarded-For`: la dirección del cliente
- `Host`: el nombre público

Si se usa la API, es preferible que el proxy **rechace** `/api/` por HTTP en lugar de redirigirlo: un cliente que siga la redirección no notaría que su token ha viajado sin cifrar.

Nadie debe llegar a `web` sin pasar por el proxy. Comprobación de estado: `/salud/`, que responde también por HTTP.

## Pruebas con HTTPS
[compose.https.yaml](../compose.https.yaml) añade Caddy con una CA propia:

```sh
desplegar/generar_env.sh
docker compose -f compose.yaml -f compose.https.yaml up --build
```

Abre <https://localhost:8443>. El navegador avisará de que no conoce la CA. Para que confíe en ella, impórtala solo en equipos de prueba:

```sh
docker compose -f compose.yaml -f compose.https.yaml cp proxy:/data/caddy/pki/authorities/local/root.crt ca.crt
```

`NOMBRE_HTTPS`, `PUERTO_HTTPS` y `PUERTO_HTTP` cambian el nombre y los puertos. Si ya usabas el Compose de desarrollo, la contraseña de su base de datos será otra: usa otro proyecto (`-p pruebas`) o borra sus volúmenes.

## Redes con proxy o CA propia
En **LLM** y **Active Directory**, **Diagnosticar** indica, sin enviar la clave ni guardar nada, si se encuentra el servidor, si conecta, por qué proxy, y qué certificados presenta. Se ejecuta desde el contenedor `web`; `worker-llm` debe tener la misma red.
- **CA propia**: pega su certificado **raíz** en PEM, y los intermedios si el servidor no los envía. Confirma la huella con quien gestione la CA: no des por bueno el que presenta el servidor. Por defecto se suma a las CA del sistema.
- **Proxy del LLM**: el del entorno (`HTTPS_PROXY`, `NO_PROXY`), ninguno o uno indicado. Con usuario y contraseña solo puede venir del entorno. Docker puede añadirlo desde `~/.docker/config.json`. Si usas el entorno, defínelo igual en `web` y `worker-llm`, con `NO_PROXY=db,web,localhost,127.0.0.1`.
- **Comprobación estricta**: Python 3.13 rechaza algunas CA antiguas que los navegadores aceptan. Se puede relajar si el diagnóstico lo aconseja; el certificado se comprueba siempre.
- **`localhost`** en la URL es el propio contenedor.

## Active Directory
Hacen falta el servidor, una cuenta de solo lectura, el DN base y los DN de los grupos con perfil de gestión y de administración. Si la CA es interna, su certificado en PEM.
- Se admiten grupos anidados. El grupo principal de una cuenta no cuenta.
- El rol se lee al entrar: un cambio de grupo tarda como máximo 8 horas.
- Un dominio y un servidor.
- **Sin cifrar (no recomendado)**, normalmente en el puerto 389: solo mientras no funcione el certificado y en una red de confianza. La contraseña de enlace y las de quienes entran viajan en claro, y la pantalla lo avisa mientras esté elegido. Si el controlador de dominio exige cifrado o firma, la conexión se rechaza: entonces hay que usar LDAPS o StartTLS.
- Si **Diagnosticar** da bien el certificado pero la conexión falla con «unable to get issuer certificate», falta la CA **raíz**: pega toda la cadena, intermedias y raíz, una detrás de otra.

## Validación de firmas con @firma (opcional)
Sin configurar, la aplicación comprueba en local que cada firma de los PDF está íntegra y quién la hizo, pero no si el prestador es de confianza ni si el certificado estaba revocado. Para eso, en **Administración → Validación de firmas (@firma)**:
- **Dirección de los servicios**, por ejemplo `https://servidor/afirmaws/services/`, distinta en pruebas y en producción. Se usa el servicio `DSSAfirmaVerify`.
- **Identificador de aplicación** y **autenticación** del alta:
  - **Usuario y contraseña** (UsernameToken), con la contraseña en resumen o en texto.
  - **Certificado de la aplicación** (BinarySecurityToken): un PKCS#12 (`.p12` o `.pfx`) con clave RSA y su contraseña.
  - Ambos se guardan cifrados y no se vuelven a mostrar.
- **Parámetro de la petición**: `dssXML` salvo que el WSDL del alta diga otro.
- La autoridad de certificación, el proxy y «Diagnosticar» funcionan como en el modelo de lenguaje. **Probar conexión** envía a @firma una firma de prueba hecha al momento, sin datos de ningún expediente.

Solo se envía a @firma **la firma y la huella de lo firmado, nunca el documento**. La validación se hace en la cola `llm`, así que `worker-llm` necesita acceso a @firma, normalmente por la Red SARA.

## Actualizar
Haz una [copia](operacion.md#copias) y después:
```sh
git pull && docker compose up --build --detach --wait web worker worker-llm
```
Las migraciones se aplican solas. Para volver atrás, restaura la copia con la versión anterior del código.
