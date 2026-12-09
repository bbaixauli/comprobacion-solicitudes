# Desarrollo

## Preparación
Requiere [uv](https://docs.astral.sh/uv/), las cabeceras de libldap y libsasl, Tesseract con español y catalán, y un PostgreSQL con un usuario que pueda crear bases de datos.

| Sistema | Paquetes |
|---|---|
| Debian, Ubuntu | `gcc libldap2-dev libsasl2-dev tesseract-ocr tesseract-ocr-spa tesseract-ocr-cat` |
| Arch | `libldap libsasl tesseract tesseract-data-spa tesseract-data-cat tesseract-data-osd` |

```sh
docker run -d --rm --name pg -e POSTGRES_USER=solicitudes -e POSTGRES_PASSWORD=ci -p 127.0.0.1:5432:5432 postgres:17
export DEBUG=1 POSTGRES_PASSWORD=ci
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Pruebas
Algunas se omiten si falta su entorno:

```sh
# Active Directory (Samba) en contenedor
bash tests/ad/preparar.sh /tmp/ca.pem && AD_PRUEBAS_CA=/tmp/ca.pem uv run pytest
# Navegador, incluida la accesibilidad con axe-core; NAVEGADOR=ruta usa un Chromium ya instalado
uv run playwright install chromium && NAVEGADOR=1 uv run pytest -m navegador
# Recorrido completo con Compose: ingesta, informe, copia y restauración
docker compose up --build -d --wait web worker worker-llm
bash tests/compose_ingesta.sh && bash tests/compose_copia.sh
```
`compose_copia.sh` **borra los volúmenes** del proyecto: no lo ejecutes sobre datos que quieras conservar.

Dos pruebas obligan a completar listas al añadir una URL: la matriz de permisos ([tests/test_permisos.py](../tests/test_permisos.py)) y lo que se audita ([auditoria/acciones.py](../auditoria/acciones.py)).

## Organización

| Carpeta | Contenido |
|---|---|
| `cuentas` | Usuarios, Active Directory, roles, cifrado y límite de intentos |
| `configuracion` | Tipos de expediente y documento, LLM, límites y variables de los prompts |
| `solicitudes` | Ingesta, OCR, análisis, revisión e informes |
| `api` | Entrada automática y sus tokens |
| `cliente` | Guion que envía los ZIP de una carpeta |
| `auditoria` | Registro de actividad |
| `operacion` | Estado, recuperación de tareas y conservación |
| `desplegar` | Guiones de instalación y copias |

## Reglas que conviene no romper
- **Acceso**: toda consulta de solicitudes parte de `Solicitud.objects.visibles_para(usuario)`.
- **Ficheros**: el original no se modifica y el nombre recibido no llega al disco. PDF e imágenes solo se abren en el subproceso de `solicitudes/extraccion.py`.
- **Cola**: en el worker usa otra conexión; encola después de confirmar la transacción, nunca dentro.
- **Tareas**: deben poder repetirse. Lo que se procese en segundo plano se añade a `operacion/recuperacion.py`.
- **LLM**: el texto de los documentos va entre marcas imprevisibles y su respuesta se valida. Lo que pueda calcular el código no se pregunta al modelo.
- **Registros**: sin documentos, secretos ni lo que escribe una persona al entrar.
- **Plantillas**: sin código ni estilos en línea; la política de seguridad los bloquea.
- **Estilos**: siguen el manual de estilos para aplicaciones internas. En `estaticos/estilo.css` solo se usan los tokens (`var(--color-…)`, `var(--fuente)`), nunca colores literales. Cada página define `{% block titulo %}` y tiene un único `<h1>`; cada tabla, `<caption>` y `scope` en las cabeceras. Las pruebas de `tests/test_estructura.py` y `tests/test_accesibilidad.py` (axe-core) lo comprueban en todas las pantallas.
- **Listados**: paginan y ordenan con `config/listados.py`. La vista declara sus columnas (`Columna(clave, título, campos de orden)`) y la plantilla incluye `_cabecera.html` en el `<thead>`, `_paginacion.html` debajo de la tabla y `_conservar.html` dentro del formulario de filtro, que va encima de la tabla. Solo se ordena por las columnas declaradas.
- **Formatos**: fechas, horas y números con los filtros de `config/filtros.py`, disponibles en todas las plantillas: `|fecha` (19/11/2026), `|fecha_larga` (19 de noviembre de 2026), `|hora` (09:05), `|fecha_hora` (con `:"segundos"` donde importan), `|numero` (1234 y 12.345,5), `|moneda` (1.250,00 €), `|porcentaje` (21 %) y `|dato:tipo` para los valores extraídos. En Python, las mismas funciones de `config/formato.py`. No se activa `USE_THOUSAND_SEPARATOR`, porque pondría puntos en los identificadores de las URL. La API y la configuración en Excel siguen en formato ISO.
- **Textos**: botones y enlaces con un verbo concreto («Guardar tipo de documento», no «Guardar»); en las filas de una tabla, el nombre del elemento en texto `.oculto`. Mensajes de error que dicen qué ha pasado y cómo resolverlo, sin culpar a nadie. Perfiles y colectivos en lugar de masculinos genéricos («perfil de gestión», «cuenta», «quien administre la aplicación»). Las siglas poco comunes se desarrollan la primera vez que aparecen en cada pantalla: «Modelo de lenguaje (LLM)». `tests/test_estructura.py` rechaza los botones genéricos y los desdoblamientos con barra, paréntesis o arroba.
- **Formularios**: `{{ form.as_p }}` usa las plantillas de `plantillas/django/forms/`, que marcan los campos obligatorios y añaden el resumen de errores. No hace falta repetirlo en cada formulario.

## Medir la calidad
Con expedientes reales etiquetados, **fuera del repositorio**. Requiere el LLM y los tipos configurados. No guarda documentos ni resultados, pero los envía al LLM.

```sh
uv run python manage.py evaluar /ruta/carpeta --minimo-tipos 90 --minimo-campos 85
```

Con `--vision nunca`, `ocr` o `siempre` se compara el acierto sin cambiar la configuración.

`/ruta/carpeta` contiene los ZIP y `etiquetas.json`:

```json
{
  "2026-001234-000001.zip": {
    "dni.pdf": {"tipo": "DNI", "campos": {"nif": "12345678Z", "caducidad": "2030-02-01"}},
    "otro.pdf": {"tipo": null},
    "varios.pdf": {"inicios": [1, 3, 4]}
  }
}
```

`inicios` mide solo la separación de un fichero con varios documentos: las páginas en las que empieza cada uno, o `[1]` si es uno solo.
