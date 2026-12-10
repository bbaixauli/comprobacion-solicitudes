# Uso

Los listados muestran 25 filas por página; debajo de la tabla se puede elegir 10, 25, 50 o 100. Pulsando el título de una columna se ordena por ella, y pulsándolo otra vez se invierte el orden. Los filtros conservan el orden y el número de filas elegidos.

## Perfil de gestión

### Subir documentación
En **Solicitudes → Subir ZIP**. El nombre debe empezar por el número de expediente, por ejemplo `2026-URB_01-000001.zip` o `2026-URB_01-000001_subsanacion.zip`. El código del tipo, en medio, admite letras sin acentos ni Ñ, cifras y `_`, y distingue mayúsculas y minúsculas: `URB_01` y `urb_01` son tipos distintos. Se pueden subir varios a la vez; cada uno muestra su resultado.

Si el expediente ya existe, la documentación **se añade**. Elige «Sustituirla» para que lo anterior deje de contar (no se borra). Desde la propia solicitud, **Añadir documentación** admite también PDF e imágenes sueltas.

Los ficheros idénticos a otros ya aportados no se vuelven a procesar.

### Revisar una solicitud
- **Falta documentación obligatoria**: lo calcula la aplicación. Si además indica que puede estar en algo sin analizar, revisa las secciones «Sin analizar» y «Ficheros».
- **Documentos esperados**: lo encontrado y sus datos. Un texto en rojo es un aviso: cita no encontrada, NIF incorrecto, fecha imposible…
- **No reconocidos**: ábrelos e indica su tipo si corresponde a alguno esperado.
- **Firma electrónica** (en cada documento PDF): quién firmó, con su NIF y el tipo de certificado (persona física, empleado público, sello de órgano, representante de una entidad), quién emitió el certificado y la fecha. Avisa si la firma no es válida, si el documento se cambió después de firmar o si el certificado no estaba vigente. Si no hay firma electrónica, la firma, si la hay, está escaneada. Si está activada la **validación con @firma**, se comprueba además si el prestador es de confianza y si el certificado estaba revocado; si no, la confianza queda «no verificada». «Validar con @firma» lo repite en un documento. El informe recibe estos datos y si el NIF de quien firma coincide con algún NIF del documento.

### Corregir
Abre un documento. A la izquierda está la página y a la derecha, sus datos; cada cita enlaza con su página.
- **Tipo**: al cambiarlo se extraen los campos del nuevo. Al confirmarlo, un nuevo análisis no lo cambia.
- **Datos**: lo extraído se conserva y la corrección se puede deshacer. Corregir un dato confirma el tipo.
- **Resumen y respuesta**: los redacta el modelo. Revísalos.
- **Reemplazado por otro documento**: deja de contar el antiguo, sin borrarlo.
- **Separar documentos**: si un fichero contiene varios, la aplicación intenta separarlos. Para corregirlo, marca las páginas en las que empieza cada uno; solo se analizan de nuevo los que cambian. «Volver a detectar» deja la decisión a la aplicación.
- **Analizar de nuevo** no pierde las correcciones.

### Informe
**Generar informe** crea una versión nueva; las anteriores se conservan. La tabla de documentación no se puede editar; el texto, sí. Antes de usarlo, atiende los avisos:
- **Datos que no figuran en la información utilizada**: pueden ser inventados o un cálculo del modelo. La ausencia de avisos no garantiza que el texto sea correcto.
- **Los datos han cambiado**: genera otro.

**Copiar informe** copia la tabla de documentación y el texto. Al pegarlo en Word o en otro procesador de textos llega con títulos, una tabla con su fila de cabecera y los párrafos del texto, tal como está en pantalla aunque no se haya guardado. Donde solo se admite texto llega con la tabla dibujada con caracteres.

## Perfil de administración
Las pantallas de administración están agrupadas en **Administración**, en la barra de navegación.

### Tipos de documento
Catálogo común a todos los expedientes: cambiar los campos de «DNI» afecta a todos los que lo usan.
- **Descripción**: ayuda al modelo a reconocerlo.
- **Campos**: la clave, en minúsculas y sin espacios, y el tipo, que decide cómo se valida.
- **Generar resumen** y **Pregunta**: hasta dos llamadas más al modelo por documento, o varias si es largo.
- **Extensiones sin analizar**: los ficheros con esa extensión se asignan a este tipo sin leer su contenido, por ejemplo `ite` en «Archivo .ite». Cuentan como documento aportado, aparecen como «Recibido sin analizar» y se revisan descargándolos. Cada extensión puede ser de un solo tipo y no se admiten las que la aplicación ya analiza (PDF, imágenes) ni `zip`. Un `.ite` debe ser realmente un ZIP; si no, queda como «No procesado».

### Tipos de expediente
El código son los seis caracteres centrales del número (letras sin acentos ni Ñ, cifras o `_`, por ejemplo `URB_01`; distingue mayúsculas y minúsculas) y no se puede cambiar. Indica los documentos esperados y si son obligatorios. Clonar crea una copia inactiva.

En ambos listados se pueden marcar varios tipos y borrarlos a la vez. Se borran los que no están en uso y se indica cuáles se han quedado: un tipo de expediente con solicitudes (puedes desactivarlo) o un tipo de documento que usa algún expediente o alguna corrección.

### Apariencia
Colores, tipografía, logo, icono de la pestaña y textos de la cabecera, el pie y la pantalla de acceso. Si una combinación de colores no alcanza el contraste necesario para la accesibilidad, se guarda pero se avisa. Ver [Apariencia](apariencia.md).

### Configuración en Excel
Los tipos de documento, sus campos, los tipos de expediente y sus documentos esperados se pueden descargar y cargar en un libro de Excel con una hoja para cada tabla. En los listados de Expedientes y Documentos:
- **Exportar esta tabla** o **toda la configuración**. Sirve también para copiarla de una instalación a otra. Es un XLSX, que también abre LibreOffice.
- **Descargar plantilla vacía**: el libro con sus columnas y una hoja de instrucciones, para preparar la configuración.
- El libro tiene título e idioma, y cada hoja es una tabla de Excel con su fila de cabecera, que se repite al imprimir. Los lectores de pantalla anuncian la columna de cada celda. Al escribir debajo de la tabla, Excel la amplía sola.
- **Importar desde Excel**: añade lo nuevo y actualiza lo que ya existe.
  - **No borra nada**: lo que no está en el fichero se queda como está. Para quitar algo, hazlo desde la aplicación.
  - Un elemento se reconoce por el nombre del documento (sin distinguir mayúsculas), el documento y la clave del campo, el código del expediente, o el expediente y el documento esperado. Para renombrar un tipo de documento, hazlo desde la aplicación.
  - Una celda vacía deja el valor que tenía, o el de por defecto si el elemento es nuevo.
  - **Todo o nada**: si hay algún error no se guarda nada, y se muestran todos los errores con su hoja, fila y columna.
  - Si cambia un plazo de conservación y con el nuevo se borrarían solicitudes ya vencidas, hay que marcar la confirmación, como al editar el tipo.

El **prompt del informe** admite variables:

| Variable | Contenido |
|---|---|
| `{{expediente}}`, `{{tipo_expediente}}`, `{{fecha}}` | Datos generales |
| `{{documentos}}` | Documentos esperados, los encontrados y sus datos |
| `{{faltan}}` | Obligatorios que faltan |
| `{{no_reconocidos}}`, `{{sin_analizar}}` | El resto |
| `{{informacion}}` | Todo lo anterior; se añade si no usas ninguna de datos |

### Envío automático (API)
En **Envío automático (API)** se activa la entrada automática y se crean los [tokens](api.md#tokens). Está desactivada hasta que se active.

### Conservación
En **Conservación** está el plazo por defecto; cada tipo puede usar ese, uno propio o no borrar nunca. Cuenta desde la última aportación. **Sin plazo no se borra nada.** El borrado es diario y definitivo; si un cambio fuera a borrar solicitudes ya, pide confirmación. Una solicitud se puede **retener** desde su página.

### Otras pantallas
- **Modelo de lenguaje (LLM)**: conexión, modelo y formato de salida. «Probar conexión» indica qué formatos admite, si ve imágenes y su contexto. Con un modelo con visión se pueden enviar también **imágenes de las páginas** (nunca, solo las leídas con reconocimiento de texto, OCR, o todas): ayudan con escaneados difíciles, pero envían al servidor imágenes de DNI, firmas y fotografías. Lo que el modelo lea en la imagen y no coincida con el texto queda señalado.
- **Active Directory**: «Probar conexión» admite una cuenta de prueba para ver qué perfil tendría.
- **Estado**: procesos, cola, errores, uso del LLM y espacio en disco.
- **Auditoría**: accesos, consultas, descargas y cambios. Las consultas repetidas se registran una vez cada diez minutos.
