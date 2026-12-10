"""Exportación e importación de los tipos de expediente y de documento en Excel.

Un libro con cuatro hojas, más una de instrucciones que se ignora al importar. Cada elemento se
identifica por su clave natural, no por el id, que cambia entre instalaciones:

    Documentos             nombre, sin distinguir mayúsculas
    Campos                 documento + clave
    Expedientes            código
    Documentos esperados   expediente + documento

La importación solo añade o actualiza: nunca borra. Una celda vacía deja el valor actual, o el
de por defecto si el elemento es nuevo. Se aplica todo o nada, y se comprueban todas las filas
antes de rechazar el fichero para mostrar todos los errores a la vez.
"""

import io
import zipfile
from dataclasses import dataclass, field

from django import forms
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.forms.models import model_to_dict
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

from .forms import TipoDocumentoForm, TipoExpedienteForm
from .models import CampoDocumento, DocumentoEsperado, TipoDocumento, TipoExpediente

MAX_BYTES = 5 * 1024 * 1024
MAX_DESCOMPRIMIDO = 50 * 1024 * 1024
MAX_ENTRADAS_ZIP = 500
MAX_FILAS = 5000
MAX_COLUMNAS = 30
MAX_CELDA = 32767  # límite de Excel
MAX_ERRORES_VISIBLES = 300
TIPO_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

INSTRUCCIONES = "Instrucciones"
DOCUMENTOS, CAMPOS = "Documentos", "Campos"
EXPEDIENTES, ESPERADOS = "Expedientes", "Documentos esperados"
SI, NO = "Sí", "No"


@dataclass(frozen=True)
class Columna:
    campo: str
    titulo: str
    clase: str = "texto"  # texto, codigo, booleano, opcion, entero
    opciones: tuple = ()  # (valor, etiqueta)
    ancho: int = 20
    # Una columna añadida después: los libros anteriores, sin ella, se siguen importando.
    opcional: bool = False


def _opciones(choices):
    return tuple((str(v), str(e)) for v, e in choices)


HOJAS = {
    DOCUMENTOS: (
        Columna("nombre", "Nombre", ancho=30),
        Columna("descripcion", "Descripción", ancho=60),
        Columna("generar_resumen", "Generar resumen", "booleano", ancho=16),
        Columna("pregunta", "Pregunta", ancho=50),
        Columna("extensiones", "Extensiones sin analizar", ancho=20, opcional=True),
    ),
    CAMPOS: (
        Columna("documento", "Documento", ancho=30),
        Columna("clave", "Clave"),
        Columna("etiqueta", "Etiqueta", ancho=30),
        Columna("tipo", "Tipo", "opcion", _opciones(CampoDocumento.Tipo.choices), ancho=14),
        Columna("descripcion", "Descripción", ancho=50),
        Columna("orden", "Orden", "entero", ancho=8),
    ),
    EXPEDIENTES: (
        Columna("codigo", "Código", "codigo", ancho=10),
        Columna("nombre", "Nombre", ancho=40),
        Columna("descripcion", "Descripción", ancho=50),
        Columna("prompt_informe", "Prompt del informe", ancho=60),
        Columna(
            "conservacion",
            "Conservación",
            "opcion",
            _opciones(TipoExpediente.Conservacion.choices),
            ancho=18,
        ),
        Columna("conservacion_dias", "Días de conservación", "entero", ancho=12),
        Columna("activo", "Activo", "booleano", ancho=8),
    ),
    ESPERADOS: (
        Columna("expediente", "Expediente", "codigo", ancho=12),
        Columna("documento", "Documento", ancho=30),
        Columna("obligatorio", "Obligatorio", "booleano", ancho=12),
        Columna("descripcion", "Descripción específica", ancho=50),
        Columna("orden", "Orden", "entero", ancho=8),
    ),
}
# Qué hojas se rellenan al exportar desde cada pantalla. Las demás van vacías, con el formato.
TABLAS = {
    "todo": set(HOJAS),
    "documentos": {DOCUMENTOS, CAMPOS},
    "expedientes": {EXPEDIENTES, ESPERADOS},
}

TEXTO_INSTRUCCIONES = [
    "Configuración de tipos de expediente y de documento",
    "",
    "Cada hoja es una tabla. La primera fila son los títulos de las columnas: no los cambies.",
    "Puedes dejar vacías las hojas que no necesites.",
    "",
    "Al importar:",
    "• Se añaden los elementos nuevos y se actualizan los que ya existen. Nunca se borra nada:",
    "  para quitar algo, hazlo desde la aplicación.",
    "• Un elemento existente se reconoce por: el nombre en Documentos (sin distinguir",
    "  mayúsculas); el documento y la clave en Campos; el código en Expedientes; y el expediente",
    "  y el documento en Documentos esperados.",
    "• Una celda vacía deja el valor que ya tenía, o el de por defecto si el elemento es nuevo.",
    "• Si hay algún error no se guarda nada, y se muestran todos los errores encontrados.",
    "",
    "Valores:",
    "• Código y Expediente: los seis caracteres del tipo de expediente (letras sin acentos,",
    "  cifras o _), por ejemplo URB_01. Las minúsculas se pasan a mayúsculas.",
    "• Sí/No: escribe Sí o No.",
    "• Tipo de campo: " + ", ".join(e for _, e in CampoDocumento.Tipo.choices) + ".",
    "• Conservación: " + ", ".join(e for _, e in TipoExpediente.Conservacion.choices) + ".",
    "• Orden: un número. Si se deja vacío en un elemento nuevo, va al final.",
    "• Extensiones sin analizar: por ejemplo, ite. Los ficheros con esa extensión se asignan al",
    "  documento sin leer su contenido. Separadas por espacios; la columna es opcional.",
    "• Un documento que se cita en Campos o en Documentos esperados debe existir ya o estar en",
    "  la hoja Documentos; lo mismo con los expedientes en Documentos esperados.",
]


# --- Exportación


class ErrorExportacion(Exception):
    pass


def _filas(hoja):
    if hoja == DOCUMENTOS:
        for d in TipoDocumento.objects.order_by("nombre"):
            yield str(d), [d.nombre, d.descripcion, d.generar_resumen, d.pregunta, d.extensiones]
    elif hoja == CAMPOS:
        campos = CampoDocumento.objects.select_related("tipo_documento")
        for c in campos.order_by("tipo_documento__nombre", "orden", "pk"):
            yield (
                f"{c.tipo_documento} / {c.clave}",
                [c.tipo_documento.nombre, c.clave, c.etiqueta, c.tipo, c.descripcion, c.orden],
            )
    elif hoja == EXPEDIENTES:
        for e in TipoExpediente.objects.order_by("codigo"):
            yield (
                str(e),
                [
                    e.codigo,
                    e.nombre,
                    e.descripcion,
                    e.prompt_informe,
                    e.conservacion,
                    e.conservacion_dias,
                    e.activo,
                ],  # fmt: skip
            )
    else:
        esperados = DocumentoEsperado.objects.select_related("tipo_expediente", "tipo_documento")
        for e in esperados.order_by("tipo_expediente__codigo", "orden", "pk"):
            yield (
                f"{e.tipo_expediente.codigo} / {e.tipo_documento}",
                [
                    e.tipo_expediente.codigo,
                    e.tipo_documento.nombre,
                    e.obligatorio,
                    e.descripcion,
                    e.orden,
                ],  # fmt: skip
            )


def _a_celda(columna, valor, elemento):
    if valor is None or valor == "":
        return None
    if columna.clase == "booleano":
        return SI if valor else NO
    if columna.clase == "opcion":
        return dict(columna.opciones).get(valor, valor)
    if columna.clase == "entero":
        return valor
    texto = str(valor)
    if len(texto) > MAX_CELDA:
        raise ErrorExportacion(
            f"«{columna.titulo}» de {elemento} supera los {MAX_CELDA} caracteres que admite Excel"
        )
    if ILLEGAL_CHARACTERS_RE.search(texto):
        raise ErrorExportacion(
            f"«{columna.titulo}» de {elemento} tiene caracteres de control que Excel no admite"
        )
    return texto


def exportar(tablas="todo"):
    """Devuelve el libro. Con tablas=None, solo el formato: la plantilla vacía."""
    rellenar = TABLAS[tablas] if tablas else set()
    libro = Workbook()
    _propiedades(libro)
    instrucciones = libro.active
    instrucciones.title = INSTRUCCIONES
    instrucciones.column_dimensions["A"].width = 100
    for linea in TEXTO_INSTRUCCIONES:
        instrucciones.append([linea or None])
    # Estilo de título del propio Excel: lo reconocen los lectores de pantalla.
    instrucciones["A1"].style = "Title"

    for nombre, columnas in HOJAS.items():
        hoja = libro.create_sheet(nombre)
        hoja.append([c.titulo for c in columnas])
        hoja.freeze_panes = "A2"
        for i, columna in enumerate(columnas, 1):
            hoja.cell(1, i).font = Font(bold=True)
            letra = get_column_letter(i)
            hoja.column_dimensions[letra].width = columna.ancho
            rango = f"{letra}2:{letra}{MAX_FILAS + 1}"
            if columna.clase == "codigo":
                # Texto: si no, Excel convierte 001234 en 1234.
                hoja.column_dimensions[letra].number_format = "@"
            lista = None
            if columna.clase == "booleano":
                lista = [SI, NO]
            elif columna.clase == "opcion":
                lista = [e for _, e in columna.opciones]
            if lista:
                validacion = DataValidation(
                    type="list",
                    formula1='"' + ",".join(lista) + '"',
                    allow_blank=True,
                    showErrorMessage=True,
                    errorTitle=columna.titulo,
                    error="Elige un valor de la lista.",
                )
                validacion.add(rango)
                hoja.add_data_validation(validacion)
        hoja.print_title_rows = "1:1"  # la cabecera se repite en cada página impresa
        if nombre in rellenar:
            _rellenar(hoja, nombre, columnas)
        _tabla(hoja, nombre, len(columnas))
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def _propiedades(libro):
    """Título, asunto e idioma del documento, que anuncian los lectores de pantalla."""
    from apariencia.models import Apariencia

    apariencia = Apariencia.para_mostrar()
    libro.properties.title = "Configuración de tipos de expediente y de documento"
    libro.properties.subject = apariencia.nombre_aplicacion
    libro.properties.creator = apariencia.organizacion or apariencia.nombre_aplicacion
    libro.properties.language = "es-ES"


def _tabla(hoja, nombre, num_columnas):
    """Los datos como tabla de Excel: los lectores de pantalla anuncian la cabecera de cada celda.

    Con la hoja vacía la tabla tiene una fila en blanco, que Excel amplía al escribir debajo.
    """
    ultima = max(hoja.max_row, 2)
    tabla = Table(
        displayName=nombre.replace(" ", ""),
        ref=f"A1:{get_column_letter(num_columnas)}{ultima}",
        tableStyleInfo=TableStyleInfo(name="TableStyleMedium2", showRowStripes=True),
    )
    hoja.add_table(tabla)


def _rellenar(hoja, nombre, columnas):
    """Las filas de la hoja con los datos actuales."""
    for fila, (elemento, valores) in enumerate(_filas(nombre), 2):
        for i, (columna, valor) in enumerate(zip(columnas, valores, strict=True), 1):
            celda = hoja.cell(fila, i)
            celda.value = _a_celda(columna, valor, elemento)
            if columna.clase == "codigo":
                celda.number_format = "@"
            if isinstance(celda.value, str):
                # Un texto que empieza por «=» se guardaría como fórmula.
                celda.data_type = "s"
                if "\n" in celda.value:
                    celda.alignment = Alignment(wrap_text=True, vertical="top")


# --- Importación


@dataclass
class Error:
    hoja: str
    fila: int | None
    columna: str
    mensaje: str


class ErrorImportacion(Exception):
    def __init__(self, errores):
        super().__init__(f"{len(errores)} errores")
        self.errores = errores


@dataclass
class Resumen:
    creados: dict = field(default_factory=dict)
    actualizados: dict = field(default_factory=dict)
    sin_cambios: dict = field(default_factory=dict)

    def contar(self, hoja, tipo):
        contador = getattr(self, tipo)
        contador[hoja] = contador.get(hoja, 0) + 1

    def __str__(self):
        partes = []
        for hoja in HOJAS:
            cifras = [
                f"{d[hoja]} {texto}"
                for d, texto in (
                    (self.creados, "nuevos"),
                    (self.actualizados, "actualizados"),
                    (self.sin_cambios, "sin cambios"),
                )
                if d.get(hoja)
            ]
            if cifras:
                partes.append(f"{hoja}: {', '.join(cifras)}")
        return "; ".join(partes) or "El fichero no tiene datos"


class CampoForm(forms.ModelForm):
    class Meta:
        model = CampoDocumento
        fields = ["clave", "etiqueta", "tipo", "descripcion", "orden"]


class EsperadoForm(forms.ModelForm):
    class Meta:
        model = DocumentoEsperado
        fields = ["obligatorio", "descripcion", "orden"]


class _ValorNoValido(Exception):
    pass


def _texto(valor):
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor).strip()


def _leer_valor(columna, valor):
    """Convierte una celda al valor del formulario. None: celda vacía."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if columna.clase == "codigo":
        # Excel convierte 001234 en el número 1234 si la celda no es de texto.
        if isinstance(valor, (int, float)) and not isinstance(valor, bool):
            if float(valor).is_integer() and 0 <= valor < 1_000_000:
                return f"{int(valor):06d}"
        texto = _texto(valor)
        # urb_01 y URB_01 son el mismo tipo, como en la aplicación y en los nombres de los ZIP.
        return texto.upper() if texto.isascii() else texto
    if columna.clase == "booleano":
        if isinstance(valor, bool):
            return valor
        texto = _texto(valor).casefold()
        if texto in {"sí", "si", "s", "x", "1", "verdadero", "true"}:
            return True
        if texto in {"no", "n", "0", "falso", "false"}:
            return False
        raise _ValorNoValido("Escribe Sí o No.")
    if columna.clase == "opcion":
        texto = _texto(valor).casefold()
        for v, etiqueta in columna.opciones:
            if texto in (v.casefold(), etiqueta.casefold()):
                return v
        raise _ValorNoValido(
            "Debe ser uno de estos valores: " + ", ".join(e for _, e in columna.opciones) + "."
        )
    if columna.clase == "entero":
        if isinstance(valor, bool):
            raise _ValorNoValido("Debe ser un número entero.")
        if isinstance(valor, (int, float)) and float(valor).is_integer():
            return int(valor)
        texto = _texto(valor)
        if texto.isascii() and texto.isdigit():
            return int(texto)
        raise _ValorNoValido("Debe ser un número entero.")
    return _texto(valor) if not isinstance(valor, str) else valor.strip()


def _abrir(fichero):
    """Comprueba el contenedor antes de que openpyxl lo descomprima."""
    errores = []
    fichero.seek(0, io.SEEK_END)
    if fichero.tell() > MAX_BYTES:
        errores.append(f"El fichero supera los {MAX_BYTES // 1024 // 1024} MB.")
    fichero.seek(0)
    if not errores:
        try:
            with zipfile.ZipFile(fichero) as z:
                entradas = z.infolist()
        except (zipfile.BadZipFile, OSError):
            errores.append("No es un fichero de Excel (.xlsx).")
        else:
            if (
                len(entradas) > MAX_ENTRADAS_ZIP
                or sum(e.file_size for e in entradas) > MAX_DESCOMPRIMIDO
            ):
                errores.append("El fichero es demasiado grande una vez descomprimido.")
    if errores:
        raise ErrorImportacion([Error("", None, "", e) for e in errores])
    fichero.seek(0)
    try:
        # data_only: de una fórmula se toma el último valor calculado, no la fórmula.
        return load_workbook(fichero, read_only=True, data_only=True)
    except Exception as e:  # openpyxl lanza muchos tipos distintos con un fichero dañado
        raise ErrorImportacion(
            [Error("", None, "", "No se puede leer el fichero de Excel (.xlsx).")]
        ) from e


def _leer(libro):
    """Hojas y filas como diccionarios {campo: valor}. Valida la estructura de todas las hojas."""
    errores = []
    datos = {}
    for nombre in libro.sheetnames:
        if nombre == INSTRUCCIONES:
            continue
        if nombre not in HOJAS:
            errores.append(
                Error(nombre, None, "", "Hoja desconocida. Las hojas válidas son: "
                      + ", ".join(HOJAS) + ".")
            )  # fmt: skip
            continue
        columnas = HOJAS[nombre]
        filas = libro[nombre].iter_rows(values_only=True, max_col=MAX_COLUMNAS)
        cabecera = next(filas, None) or ()
        por_titulo = {c.titulo.casefold(): c for c in columnas}
        posiciones, vistas = {}, set()
        for i, titulo in enumerate(cabecera):
            if titulo is None or not str(titulo).strip():
                continue
            clave = str(titulo).strip().casefold()
            if clave not in por_titulo:
                errores.append(Error(nombre, 1, str(titulo), "Columna desconocida."))
            elif clave in vistas:
                errores.append(Error(nombre, 1, str(titulo), "Columna repetida."))
            else:
                vistas.add(clave)
                posiciones[i] = por_titulo[clave]
        for c in columnas:
            if c.titulo.casefold() not in vistas and not c.opcional:
                errores.append(Error(nombre, 1, c.titulo, "Falta la columna."))
        if any(e.hoja == nombre for e in errores):
            continue
        datos[nombre] = []
        for numero, fila in enumerate(filas, 2):
            if numero > MAX_FILAS + 1:
                errores.append(Error(nombre, None, "", f"Tiene más de {MAX_FILAS} filas."))
                break
            if all(v is None or (isinstance(v, str) and not v.strip()) for v in fila):
                continue
            valores, problemas = {}, []
            for i, columna in posiciones.items():
                celda = fila[i] if i < len(fila) else None
                try:
                    valores[columna.campo] = _leer_valor(columna, celda)
                except _ValorNoValido as e:
                    problemas.append(Error(nombre, numero, columna.titulo, str(e)))
            datos[nombre].append((numero, valores, problemas))
    if not errores and not datos:
        errores.append(Error("", None, "", "El fichero no tiene ninguna hoja de configuración."))
    if errores:
        raise ErrorImportacion(errores)
    return datos


def _datos_formulario(form_class, instancia, valores):
    """Parte de los valores actuales (o los de por defecto) y aplica las celdas no vacías."""
    campos = form_class._meta.fields
    base = model_to_dict(instancia, fields=campos)
    base |= {k: v for k, v in valores.items() if k in campos and v is not None}
    datos = {}
    for k, v in base.items():
        if isinstance(v, bool):
            if v:
                datos[k] = "on"
        elif v is not None:
            datos[k] = str(v)
    return datos


class _Importacion:
    def __init__(self, datos, confirmar):
        self.datos = datos
        self.confirmar = confirmar
        self.errores = []
        self.resumen = Resumen()
        # Claves que han fallado en su hoja: lo que dependa de ellas no se comprueba otra vez.
        self.documentos_mal, self.expedientes_mal = set(), set()

    def error(self, hoja, fila, columna, mensaje):
        self.errores.append(Error(hoja, fila, columna, mensaje))

    def filas(self, hoja, clave):
        """Filas de la hoja con su clave, sin las que tienen valores ilegibles ni las repetidas."""
        vistas = {}
        titulos = {c.campo: c.titulo for c in HOJAS[hoja]}
        for numero, valores, problemas in self.datos.get(hoja, []):
            self.errores.extend(problemas)
            k = clave(valores)
            faltan = [titulos[c] for c, v in zip(clave.campos, k, strict=True) if v is None]
            if faltan:
                for titulo in faltan:
                    self.error(hoja, numero, titulo, "Es obligatorio.")
                continue
            k = tuple(v.casefold() if isinstance(v, str) else v for v in k)
            if k in vistas:
                self.error(hoja, numero, "", f"Repetido: ya está en la fila {vistas[k]}.")
                continue
            vistas[k] = numero
            yield numero, valores, not problemas

    def guardar(self, hoja, numero, form, instancia):
        titulos = {c.campo: c.titulo for c in HOJAS[hoja]}
        if not form.is_valid():
            for campo, mensajes in form.errors.items():
                columna = titulos.get(campo, "")
                if campo == "confirmar":
                    columna = titulos["conservacion"]
                    mensajes = [
                        f"{m} Para aplicarlo, marca la confirmación al importar." for m in mensajes
                    ]
                for m in mensajes:
                    self.error(hoja, numero, columna, m)
            return None
        cambios = [c for c in form.changed_data if c != "confirmar"]
        if instancia.pk and not cambios:
            self.resumen.contar(hoja, "sin_cambios")
            return form.instance
        nuevo = instancia.pk is None
        try:
            with transaction.atomic():
                guardado = form.save()
        except IntegrityError:
            self.error(hoja, numero, "", "Choca con otro elemento ya existente.")
            return None
        self.resumen.contar(hoja, "creados" if nuevo else "actualizados")
        return guardado

    def documento(self, nombre):
        return TipoDocumento.objects.filter(nombre__iexact=nombre).first()

    def expediente(self, codigo):
        return TipoExpediente.objects.filter(codigo=codigo).first()

    def referencia(self, hoja, numero, columna, valor, buscar, mal, otra_hoja):
        objeto = buscar(valor)
        if objeto is None:
            if valor.casefold() in mal:
                mensaje = f"«{valor}» tiene errores en la hoja {otra_hoja}."
                self.error(hoja, numero, columna, mensaje)
            else:
                self.error(
                    hoja, numero, columna,
                    f"No existe «{valor}»: añádelo en la hoja {otra_hoja} o en la aplicación.",
                )  # fmt: skip
        return objeto

    @staticmethod
    def _siguiente_orden(consulta):
        return (consulta.aggregate(m=Max("orden"))["m"] or 0) + 10

    def documentos(self):
        clave = _clave("nombre")
        for numero, valores, legible in self.filas(DOCUMENTOS, clave):
            nombre = valores["nombre"]
            instancia = self.documento(nombre) or TipoDocumento()
            if not legible:
                self.documentos_mal.add(nombre.casefold())
                continue
            datos = _datos_formulario(TipoDocumentoForm, instancia, valores)
            if instancia.pk:
                datos["nombre"] = instancia.nombre  # se reconoce sin mayúsculas: no se renombra
            form = TipoDocumentoForm(datos, instance=instancia)
            if self.guardar(DOCUMENTOS, numero, form, instancia) is None:
                self.documentos_mal.add(nombre.casefold())

    def campos(self):
        clave = _clave("documento", "clave")
        for numero, valores, legible in self.filas(CAMPOS, clave):
            documento = self.referencia(
                CAMPOS, numero, "Documento", valores["documento"], self.documento,
                self.documentos_mal, DOCUMENTOS,
            )  # fmt: skip
            if documento is None or not legible:
                continue
            instancia = CampoDocumento.objects.filter(
                tipo_documento=documento, clave=valores["clave"]
            ).first() or CampoDocumento(tipo_documento=documento)
            if instancia.pk is None and valores.get("orden") is None:
                valores["orden"] = self._siguiente_orden(documento.campos)
            form = CampoForm(_datos_formulario(CampoForm, instancia, valores), instance=instancia)
            self.guardar(CAMPOS, numero, form, instancia)

    def expedientes(self):
        clave = _clave("codigo")
        for numero, valores, legible in self.filas(EXPEDIENTES, clave):
            codigo = valores["codigo"]
            instancia = self.expediente(codigo) or TipoExpediente()
            if not legible:
                self.expedientes_mal.add(codigo.casefold())
                continue
            datos = _datos_formulario(TipoExpedienteForm, instancia, valores)
            if self.confirmar:
                datos["confirmar"] = "on"
            form = TipoExpedienteForm(datos, instance=instancia)
            if self.guardar(EXPEDIENTES, numero, form, instancia) is None:
                self.expedientes_mal.add(codigo.casefold())

    def esperados(self):
        clave = _clave("expediente", "documento")
        for numero, valores, legible in self.filas(ESPERADOS, clave):
            expediente = self.referencia(
                ESPERADOS, numero, "Expediente", valores["expediente"], self.expediente,
                self.expedientes_mal, EXPEDIENTES,
            )  # fmt: skip
            documento = self.referencia(
                ESPERADOS, numero, "Documento", valores["documento"], self.documento,
                self.documentos_mal, DOCUMENTOS,
            )  # fmt: skip
            if expediente is None or documento is None or not legible:
                continue
            instancia = DocumentoEsperado.objects.filter(
                tipo_expediente=expediente, tipo_documento=documento
            ).first() or DocumentoEsperado(tipo_expediente=expediente, tipo_documento=documento)
            if instancia.pk is None and valores.get("orden") is None:
                valores["orden"] = self._siguiente_orden(expediente.esperados)
            form = EsperadoForm(
                _datos_formulario(EsperadoForm, instancia, valores), instance=instancia
            )
            self.guardar(ESPERADOS, numero, form, instancia)


def _clave(*campos):
    def clave(valores):
        return tuple(valores.get(c) for c in campos)

    clave.campos = campos
    return clave


def importar(fichero, confirmar=False):
    """Aplica el libro y devuelve un Resumen, o lanza ErrorImportacion sin guardar nada.

    Los documentos van antes que los campos y los expedientes, que los citan.
    """
    libro = _abrir(fichero)
    try:
        datos = _leer(libro)
    finally:
        libro.close()
    importacion = _Importacion(datos, confirmar)
    with transaction.atomic():
        importacion.documentos()
        importacion.campos()
        importacion.expedientes()
        importacion.esperados()
        if importacion.errores:
            orden = list(HOJAS)
            importacion.errores.sort(key=lambda e: (orden.index(e.hoja), e.fila or 0))
            raise ErrorImportacion(importacion.errores)
    return importacion.resumen
