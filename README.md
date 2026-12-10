# Comprobación de solicitudes

Aplicación web para revisar la documentación de solicitudes administrativas. Recibe los documentos de un expediente, reconoce qué son, extrae sus datos, indica qué falta y prepara un informe. **Ayuda a la revisión; no la sustituye**: lo que propone el modelo se puede comprobar y corregir.

## Qué hace

1. **Recibe**, desde la web o por una API, un ZIP cuyo nombre empieza por el número de expediente (`AAAA-TTTTTT-NNNNNN`), o ficheros sueltos añadidos a una solicitud: PDF, JPEG, PNG, TIFF, WebP y HEIC.
2. **Lee** el texto de cada página, con OCR en español y catalán cuando hace falta.
3. **Clasifica** cada documento y **extrae** los campos definidos para su tipo, con página y cita. Opcionalmente, lo resume y responde a una pregunta.
4. **Comprueba** con código, sin el modelo, que las citas existen, que los NIF, IBAN, fechas e importes son válidos y qué documentación obligatoria falta.
5. **Permite revisar**: documento y datos a la vista, correcciones, aportaciones posteriores y reemplazos.
6. **Genera un informe** editable con una tabla de documentación escrita por el código.

| Perfil | Puede |
|---|---|
| Gestión | Subir documentación, revisar, corregir y generar informes |
| Administración | Lo anterior y configurar tipos de expediente y documento, prompts, LLM, directorio, límites y conservación; consultar auditoría y estado |

## Probarlo

Requiere Docker, o Podman con Docker Compose.

```sh
docker compose up --build
docker compose exec web python manage.py crear_cuenta_emergencia NOMBRE
```

Abre <http://localhost:8000> y entra con esa cuenta. Estos valores son **solo para desarrollo**. Para probar con HTTPS, como en producción, consulta [Instalación](docs/instalacion.md).

Para ver un expediente completo:

1. **Documentos**: crea un tipo, por ejemplo «DNI», con sus campos.
2. **Expedientes**: crea un tipo con un código de seis caracteres (letras sin acentos ni Ñ, cifras o `_`, por ejemplo `URB_01`; distingue mayúsculas y minúsculas) y añade los documentos esperados.
3. **LLM**: configura la conexión con LiteLLM y pulsa «Probar conexión».
4. **Solicitudes**: sube un ZIP como `2026-URB_01-000001.zip`, donde `URB_01` es el código del tipo.

## Documentación

| Documento | Para |
|---|---|
| [Uso](docs/uso.md) | Personal de gestión y de administración |
| [Instalación](docs/instalacion.md) | Quien despliega la aplicación |
| [API](docs/api.md) | Quien envía documentación desde un proceso automático |
| [Operación](docs/operacion.md) | Copias, restauración, incidencias y conservación |
| [Apariencia](docs/apariencia.md) | Colores, logo y textos; valores para el Ayuntamiento de Valladolid |
| [Desarrollo](docs/desarrollo.md) | Quien modifica el código |

## Cómo está hecha

```
navegador ── proxy HTTPS ── web (Django) ── PostgreSQL ── worker (ZIP, OCR)
                              │                 │
                           Active            worker-llm ── LiteLLM ── modelo
                          Directory
```

- **Django y PostgreSQL**; la cola de tareas (Procrastinate) también está en PostgreSQL.
- **Dos procesos de trabajo**: uno para el OCR y otro para el LLM, de modo que esperar al modelo no frena la lectura.
- **Contenido no confiable**: PDF e imágenes se leen en subprocesos aislados. El texto de los documentos se envía al modelo como dato, sin herramientas y con la respuesta acotada.

## Límites conocidos

- **Calidad sin medir** con documentos y modelo reales: usa `manage.py evaluar` ([Desarrollo](docs/desarrollo.md#medir-la-calidad)) antes de confiar en los resultados.
- El OCR puede confundir cifras y letras. El dígito de control señala la mayoría de errores en un NIF o IBAN, pero no en un importe, una fecha o un nombre.
- Que una cita exista no garantiza que el modelo haya elegido el valor adecuado.
- La separación de ficheros con varios documentos depende del modelo; se puede corregir a mano.

## Datos personales

La aplicación trata documentación personal. **No subas expedientes al repositorio**: los ZIP y PDF están excluidos, pero las imágenes no. El texto de los documentos se envía al servidor LLM configurado; si se activa la visión, también imágenes de sus páginas.
