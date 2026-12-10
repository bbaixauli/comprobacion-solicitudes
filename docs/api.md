# API de entrada

Permite que un proceso automático envíe documentación. Solo sirve para **enviar ZIP y consultar el estado de lo enviado**: no da acceso a los expedientes. No usa Active Directory ni cuentas de personas.

## Tokens
Se gestionan con el perfil de administración, en **Administración → Envío automático (API)**:

1. Activa la API.
2. Crea un token por proceso, con su caducidad, los tipos de expediente y, si es posible, las direcciones desde las que se usará.
3. Cópialo: **se muestra una sola vez** y la aplicación solo guarda su huella. Guárdalo en el almacén de credenciales del proceso.

Para renovarlo, crea otro, cámbialo en el proceso y revoca el anterior. **Estado** avisa un mes antes de que caduque. Si se filtra o se pierde, revócalo: deja de funcionar al momento.

## Enviar
`POST /api/v1/envios/`, siempre por HTTPS, como `multipart/form-data`:

| Campo | Valor |
|---|---|
| `fichero` | El ZIP. Su nombre empieza por el número de expediente, `AAAA-TTTTTT-NNNNNN`, donde `TTTTTT` es el código del tipo (letras sin acentos ni Ñ, cifras o `_`; distingue mayúsculas y minúsculas): `2026-001234-000001.zip`, `2026-URB_01-000001.zip` |
| `modo` | `anadir` (por defecto) o `sustituir`, si el token lo permite |

Con `curl`, leyendo el token de un fichero para que no se vea en la lista de procesos:
```sh
curl --fail-with-body --header @cabecera.txt \
  --form "fichero=@2026-001234-000001.zip" https://servidor/api/v1/envios/
```
`cabecera.txt` contiene `Authorization: Bearer sol_…` y solo lo puede leer su dueño.

Con PowerShell 7:
```powershell
$token = Get-Content token.txt | ConvertTo-SecureString -AsPlainText -Force
Invoke-RestMethod -Method Post -Uri https://servidor/api/v1/envios/ `
  -Authentication Bearer -Token $token `
  -Form @{ fichero = Get-Item 2026-001234-000001.zip }
```

Respuesta:
```json
{
  "id": 42,
  "expediente": "2026-001234-000001",
  "aportacion": 1,
  "sha256": "…",
  "estado": "pendiente",
  "error": "",
  "ficheros": {},
  "repetido": false
}
```
Llega en cuanto el ZIP está comprobado y guardado; el OCR y el análisis siguen después. Compara `sha256` con el tuyo para confirmar que llegó íntegro.

## Respuestas

| Código | Significado | Qué hacer |
|---|---|---|
| 201 | Recibido | Archivar el ZIP |
| 200 | Ya se había recibido lo mismo (`repetido`) | Archivar el ZIP |
| 400 | Petición mal formada | Corregir el proceso |
| 401 | Token ausente, caducado o revocado | Parar y avisar |
| 403 | No permitido: dirección, tipo, sustituir, HTTP o API desactivada | Ver `error`; avisar |
| 413 | Supera el tamaño máximo | No reintentar |
| 422 | Nombre, ZIP o tipo de expediente no válidos | No reintentar; ver `mensaje` |
| 429 | Demasiadas peticiones o fallos | Reintentar tras `Retry-After` segundos |
| 503 | Cola o disco llenos | Reintentar tras `Retry-After` segundos |
| Otro 5xx o corte | Fallo pasajero | Reintentar |

Los errores llevan `error` (código estable) y `mensaje` (texto para personas). No sigas redirecciones: expondrían el token.

**Reintentar es seguro.** El mismo ZIP, o uno generado de nuevo con los mismos ficheros, no crea otra aportación mientras la anterior cuente. Al añadir, los ficheros ya aportados no se vuelven a procesar.

Lo que llega por la API se procesa después de lo que suben las personas.

## Consultar
`GET /api/v1/envios/<id>/` devuelve los mismos datos, solo de los envíos de ese token. `estado` es `pendiente`, `extraido` o `error`; `ficheros` indica cuántos hay en cada estado (`pendiente`, `procesando`, `procesado`, `no_procesado`, `sin_analizar`, `duplicado`, `error`), sin nombres ni contenido. `sin_analizar` son los que se reciben sin leer su contenido por su extensión, como los `.ite`. Cuando no quedan `pendiente` ni `procesando`, la lectura ha terminado; el análisis puede seguir.

## Enviar una carpeta
[cliente/enviar_zip.py](../cliente/enviar_zip.py) usa esta API y solo necesita Python 3.9 o posterior:

```sh
python3 enviar_zip.py --url https://servidor --carpeta /ruta/entrada --token-fichero /ruta/token
```

- Envía los ZIP que han dejado de crecer, del más antiguo al más reciente.
- Mueve los enviados a `enviados/` y los no admitidos a `rechazados/`, con el motivo en un `.txt`. Nunca borra nada: vacía esas carpetas según vuestro plazo de conservación.
- Reintenta los fallos pasajeros. Ante un error de token o de configuración se detiene sin mover nada.
- Con una CA interna, añade `--ca ca.pem`. En Linux, el fichero del token debe ser legible solo por su dueño.

| Salida | Significado |
|---|---|
| 0 | Correcto |
| 1 | Hay ZIP rechazados |
| 2 | Error de configuración o de permisos, o ya hay otra ejecución en marcha |
| 3 | Quedan pendientes por un fallo pasajero |

Ejemplo con cron, cada cinco minutos:
```
*/5 * * * * python3 /opt/enviar_zip.py --url https://servidor --carpeta /datos/entrada --token-fichero /etc/solicitudes/token >>/var/log/enviar_zip.log 2>&1
```
Quien deposite los ZIP debería copiarlos con otro nombre (por ejemplo, `.tmp`) y cambiarlo al terminar.
