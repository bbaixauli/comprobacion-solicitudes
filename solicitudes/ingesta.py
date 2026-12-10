"""Entrada de un ZIP, sea desde la web o, más adelante, desde un script."""

import hashlib
import logging
import re
import stat
import unicodedata
import zipfile
import zlib
from pathlib import PurePosixPath

from django.core.files.base import File
from django.core.files.temp import NamedTemporaryFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from auditoria.registro import registrar
from configuracion.models import LimitesSubida, TipoDocumento, TipoExpediente

from . import formatos
from .models import Documento, Envio, Fichero, Solicitud

log = logging.getLogger(__name__)
MB = 1024 * 1024
BLOQUE = MB
# El código del tipo admite minúsculas en el nombre del fichero; se guarda en mayúsculas.
NUMERO = re.compile(r"[0-9]{4}-[A-Za-z0-9_]{6}-[0-9]{6}")
IGNORADOS = {".ds_store", "thumbs.db", "desktop.ini"}


# De un fichero dañado dentro de un ZIP.
ERRORES_ZIP = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)


class ErrorIngesta(Exception):
    """str(e) es el mensaje que devuelve la API y no cambia: lo pueden leer otros programas.

    `en_pantalla` añade cómo resolverlo, para quien sube la documentación.
    """

    def __init__(self, mensaje, en_pantalla=None):
        super().__init__(mensaje)
        self.en_pantalla = en_pantalla or mensaje


def numero_expediente(nombre):
    nombre = nombre.replace("\\", "/").rsplit("/", 1)[-1]
    encontrado = NUMERO.match(nombre)
    if not encontrado or not nombre.lower().endswith(".zip") or nombre[encontrado.end()].isalnum():
        raise ErrorIngesta(
            "El nombre debe empezar por AAAA-TTTTTT-NNNNNN y terminar en .zip",
            "El nombre del fichero debe empezar por el número de expediente y terminar en .zip, "
            "por ejemplo 2026-URB_01-000001.zip. Cámbiale el nombre y súbelo de nuevo.",
        )
    return encontrado.group().upper()


def huella(archivo):
    h = hashlib.sha256()
    archivo.seek(0)
    while bloque := archivo.read(BLOQUE):
        h.update(bloque)
    archivo.seek(0)
    return h.hexdigest()


def _nombre(info):
    """Nombre de la entrada. Sin la marca UTF-8, Windows en español usa la página 850."""
    nombre = info.orig_filename
    if not info.flag_bits & 0x800:
        datos = nombre.encode("cp437", "replace")
        try:
            nombre = datos.decode("utf-8")
        except UnicodeDecodeError:
            nombre = datos.decode("cp850")
    return unicodedata.normalize("NFC", nombre.replace("\\", "/"))


def revisar_zip(archivo, limites):
    """Comprueba el índice del ZIP y devuelve [(ruta, entrada)] de sus ficheros."""
    try:
        with zipfile.ZipFile(archivo) as z:
            entradas = z.infolist()
    except (zipfile.BadZipFile, zlib.error, ValueError, EOFError, OSError, NotImplementedError):
        raise ErrorIngesta(
            "El fichero no es un ZIP válido o está dañado",
            "El fichero no es un ZIP válido o está dañado. Vuelve a crearlo y súbelo de nuevo.",
        ) from None
    ficheros, vistos, total = [], set(), 0
    for info in entradas:
        ruta = _nombre(info)
        partes = ruta.split("/")
        if (
            ruta.startswith("/")
            or ".." in partes
            or re.match(r"[A-Za-z]:", ruta)
            or any(unicodedata.category(ch) in ("Cc", "Cs") for ch in ruta)
            or stat.S_ISLNK(info.external_attr >> 16)
        ):
            raise ErrorIngesta(
                "El ZIP contiene rutas no permitidas",
                "El ZIP contiene rutas no permitidas (absolutas, con «..» o enlaces). Vuelve a "
                "crearlo desde la carpeta de la documentación.",
            )
        if info.flag_bits & 0x1:
            raise ErrorIngesta(
                "El ZIP está cifrado", "El ZIP tiene contraseña. Vuelve a crearlo sin contraseña."
            )
        if ruta.endswith("/"):
            continue
        if partes[0] == "__MACOSX" or partes[-1].lower() in IGNORADOS:
            continue
        ruta = str(PurePosixPath(ruta))
        if len(ruta) > 1024:
            raise ErrorIngesta(
                "El ZIP contiene rutas demasiado largas",
                "El ZIP contiene rutas demasiado largas. Acorta los nombres de las carpetas y los "
                "ficheros y vuelve a crearlo.",
            )
        if ruta in vistos:
            raise ErrorIngesta(
                "El ZIP contiene ficheros con el mismo nombre",
                "El ZIP contiene dos ficheros con el mismo nombre. Cambia el nombre de uno y "
                "vuelve a crearlo.",
            )
        vistos.add(ruta)
        total += info.file_size
        ficheros.append((ruta, info))
        if len(ficheros) > limites.max_ficheros:
            mensaje = f"El ZIP tiene más de {limites.max_ficheros} ficheros"
            raise ErrorIngesta(mensaje, f"{mensaje}. Divídelo en varios ZIP.")
        if total > limites.max_descomprimido_mb * MB:
            mensaje = f"El ZIP descomprimido supera {limites.max_descomprimido_mb} MB"
            raise ErrorIngesta(mensaje, f"{mensaje}. Divídelo en varios ZIP.")
    if not ficheros:
        raise ErrorIngesta(
            "El ZIP está vacío", "El ZIP está vacío. Comprueba que has elegido el fichero correcto."
        )
    return ficheros


def _validar(archivo, numero):
    limites = LimitesSubida.actual()
    archivo.seek(0, 2)
    if archivo.tell() > limites.max_zip_mb * MB:
        raise ErrorIngesta(
            f"Supera {limites.max_zip_mb} MB",
            f"El ZIP supera el máximo de {limites.max_zip_mb} MB. Divídelo en varios ZIP.",
        )
    tipo = TipoExpediente.objects.filter(codigo=numero[5:11]).first()
    if tipo is None:
        raise ErrorIngesta(
            f"El tipo de expediente {numero[5:11]} no está configurado",
            f"El tipo de expediente {numero[5:11]} no está configurado. Comprueba el número del "
            "expediente o pide a quien administre la aplicación que dé de alta el tipo.",
        )
    if not tipo.activo:
        raise ErrorIngesta(
            f"El tipo de expediente {numero[5:11]} no está activo",
            f"El tipo de expediente {numero[5:11]} no está activo. Comprueba el número del "
            "expediente o pide a quien administre la aplicación que active el tipo.",
        )
    archivo.seek(0)
    revisar_zip(archivo, limites)


def ingestar_zip(
    archivo,
    nombre,
    usuario=None,
    sustituye=False,
    numero=None,
    token=None,
    request=None,
    reutilizar=False,
):
    """Valida y guarda un ZIP. La extracción y el OCR se hacen en segundo plano.

    Por defecto añade a lo ya recibido. Sin `numero`, se obtiene del nombre. Lo envía una persona
    o un token de la API.

    Con `reutilizar` devuelve (envío, si es nuevo): si ya se había recibido lo mismo, el que había.
    """
    from .tasks import encolar, extraer_envio

    numero = numero or numero_expediente(nombre)
    _validar(archivo, numero)
    sha = huella(archivo)
    contenido = _huellas(archivo) if reutilizar and not sustituye else set()

    envio = Envio(
        nombre_original=nombre[-255:],
        sha256=sha,
        usuario=usuario,
        token=token,
        sustituye=sustituye,
    )
    try:
        with transaction.atomic():
            Solicitud.objects.get_or_create(numero=numero)
            # El bloqueo evita dos envíos simultáneos con la misma versión, o repetidos.
            solicitud = Solicitud.objects.select_for_update().get(numero=numero)
            if reutilizar and (previo := _ya_recibido(solicitud, sha, contenido, sustituye)):
                return previo, False
            ultima = solicitud.envios.aggregate(v=Max("version"))["v"] or 0
            envio.solicitud, envio.version = solicitud, ultima + 1
            envio.archivo.save("envio.zip", File(archivo), save=False)
            envio.save()
            solicitud.estado = Solicitud.Estado.PROCESANDO
            solicitud.save(update_fields=["estado"])
            registrar(
                "aportar documentación",
                usuario,
                request,
                expediente=numero,
                objeto=f"aportacion/{envio.version}",
                detalle="sustituye" if sustituye else "añade",
                nombre=str(token) if token else "",
            )
            encolar(extraer_envio, envio, envio_id=envio.pk)
    except BaseException:
        if envio.archivo:
            envio.archivo.storage.delete(envio.archivo.name)
        raise
    log.info("Envío %s de %s recibido de %s", envio.version, numero, usuario or token)
    return (envio, True) if reutilizar else envio


def _huellas(archivo):
    """Huellas de los ficheros del ZIP, o vacío si alguno no se puede leer."""
    limites, r = LimitesSubida.actual(), set()
    restante = limites.max_descomprimido_mb * MB
    try:
        entradas = revisar_zip(archivo, limites)
        with zipfile.ZipFile(archivo) as z:
            for _, info in entradas:
                h = hashlib.sha256()
                with z.open(info) as f:
                    while bloque := f.read(BLOQUE):
                        restante -= len(bloque)
                        if restante < 0:
                            return set()
                        h.update(bloque)
                r.add(h.hexdigest())
    except ERRORES_ZIP:
        return set()
    return r


def _ya_recibido(solicitud, sha, contenido, sustituye):
    """Envío vigente con lo mismo: el mismo ZIP o, al añadir, los mismos ficheros."""
    vigentes = solicitud.vigentes()
    iguales = [e for e in vigentes if e.sha256 == sha]
    if sustituye:
        # Solo si ya es lo único que cuenta: si no, sustituir sí cambia algo.
        return iguales[0] if iguales and len(vigentes) == 1 else None
    if iguales:
        return iguales[-1]
    # Un ZIP generado de nuevo con los mismos ficheros cambia de huella.
    recibidos = set(
        Fichero.objects.filter(envio__in=vigentes)
        .exclude(estado=Fichero.Estado.ERROR)
        .values_list("sha256", flat=True)
    )
    return vigentes[-1] if contenido and contenido <= recibidos else None


def _es_zip(subido):
    return subido.name.lower().endswith(".zip")


def _empaquetar(sueltos, destino):
    usados = set()
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_STORED) as z:
        for subido in sueltos:
            ruta = PurePosixPath(subido.name)
            nombre, n = ruta.name, 1
            while nombre in usados:
                n += 1
                nombre = f"{ruta.stem} ({n}){ruta.suffix}"
            usados.add(nombre)
            with z.open(zipfile.ZipInfo(nombre), "w") as entrada:
                subido.seek(0)
                while bloque := subido.read(BLOQUE):
                    entrada.write(bloque)


def aportar(solicitud, subidos, usuario, sustituye=False):
    """Añade ZIP y ficheros sueltos a una solicitud. Se valida todo antes de guardar nada."""
    numero, paquetes = solicitud.numero, []
    sueltos = [s for s in subidos if not _es_zip(s)]
    sin_analizar = TipoDocumento.por_extension() if sueltos else {}
    for subido in sueltos:
        subido.seek(0)
        if not formatos.detectar(subido.read(formatos.BYTES)) and not _tipo_sin_analizar(
            subido.name, subido, sin_analizar
        ):
            raise ErrorIngesta(
                f"{subido.name}: tipo de fichero no admitido",
                f"{subido.name}: este tipo de fichero no se admite. Envía PDF, imágenes (JPEG, "
                "PNG, TIFF, WebP o HEIF) o un ZIP.",
            )
    for subido in subidos:
        if _es_zip(subido):
            otro = NUMERO.match(subido.name)
            if otro and otro.group() != numero:
                raise ErrorIngesta(
                    f"{subido.name}: corresponde a otro expediente",
                    f"{subido.name}: corresponde a otro expediente. Añádelo en la solicitud de "
                    "ese expediente.",
                )
            paquetes.append((subido, subido.name))
    with NamedTemporaryFile() as temporal:
        if sueltos:
            _empaquetar(sueltos, temporal)
            paquetes.append((temporal, ", ".join(s.name for s in sueltos)[:255]))
        for archivo, nombre in paquetes:
            try:
                _validar(archivo, numero)
            except ErrorIngesta as e:
                raise ErrorIngesta(f"{nombre}: {e}", f"{nombre}: {e.en_pantalla}") from e
        # Solo la primera sustituye: las demás de esta misma subida se suman a ella.
        return [
            ingestar_zip(archivo, nombre, usuario, sustituye and n == 0, numero)
            for n, (archivo, nombre) in enumerate(paquetes)
        ]


def extraer(envio):
    """Extrae los ficheros, todo o nada. Uno dañado queda en error sin impedir el resto."""
    limites = LimitesSubida.actual()
    restante = limites.max_descomprimido_mb * MB
    sin_analizar = TipoDocumento.por_extension()
    creados = []
    try:
        with envio.archivo.open() as archivo, transaction.atomic():
            entradas = revisar_zip(archivo, limites)
            with zipfile.ZipFile(archivo) as z:
                for ruta, info in entradas:
                    fichero = Fichero(envio=envio, ruta_original=ruta)
                    creados.append(fichero)
                    tipo = None
                    try:
                        escrito, tipo = _extraer_uno(z, info, fichero, restante, sin_analizar)
                        restante -= escrito
                    except ERRORES_ZIP:
                        fichero.estado = Fichero.Estado.ERROR
                        fichero.error = "El fichero está dañado dentro del ZIP"
                    fichero.save()
                    if tipo:
                        _documento_sin_analizar(fichero, tipo)
            envio.estado = Envio.Estado.EXTRAIDO
            envio.save(update_fields=["estado"])
    except BaseException:
        for fichero in creados:
            if fichero.archivo:
                fichero.archivo.storage.delete(fichero.archivo.name)
        raise


def _extraer_uno(z, info, fichero, restante, sin_analizar):
    """Guarda el fichero. Devuelve lo escrito y, si se recibe sin analizar, su tipo."""
    h, escrito = hashlib.sha256(), 0
    with NamedTemporaryFile() as temporal:
        with z.open(info) as origen:
            while bloque := origen.read(BLOQUE):
                escrito += len(bloque)
                # El tamaño declarado en el índice puede ser falso.
                if escrito > restante:
                    raise ErrorIngesta(
                        "El ZIP descomprimido supera el límite",
                        "El ZIP descomprimido supera el límite. Divídelo en varios ZIP.",
                    )
                h.update(bloque)
                temporal.write(bloque)
        temporal.seek(0)
        fichero.formato = formatos.detectar(temporal.read(formatos.BYTES))
        temporal.seek(0)
        fichero.sha256 = h.hexdigest()
        tipo = None
        if original := _ya_aportado(fichero):
            fichero.estado, fichero.duplicado_de = Fichero.Estado.DUPLICADO, original
        elif not fichero.formato:
            tipo = _tipo_sin_analizar(fichero.ruta_original, temporal, sin_analizar)
            fichero.estado = Fichero.Estado.SIN_ANALIZAR if tipo else Fichero.Estado.NO_PROCESADO
        temporal.seek(0)
        fichero.archivo.save("fichero", File(temporal), save=False)
    return escrito, tipo


def _extension(nombre):
    return PurePosixPath(nombre).suffix.lower().lstrip(".")


def _tipo_sin_analizar(nombre, archivo, sin_analizar):
    """Tipo de documento por la extensión, si su contenido encaja con ella. No se lee más."""
    extension = _extension(nombre)
    if extension not in sin_analizar:
        return None
    archivo.seek(0)
    cabecera = archivo.read(formatos.BYTES)
    return sin_analizar[extension] if formatos.encaja(extension, cabecera) else None


def _documento_sin_analizar(fichero, tipo):
    """El documento del fichero, con el tipo asignado por el código. No pasa por el modelo."""
    Documento.objects.create(
        fichero=fichero,
        estado=Documento.Estado.ANALIZADO,
        analizado=timezone.now(),
        tipo=tipo,
        tipo_nombre=tipo.nombre,
        motivo=f"Reconocido por su extensión .{_extension(fichero.ruta_original)}",
    )


def _ya_aportado(fichero):
    """Fichero idéntico de una aportación anterior que sigue contando."""
    envio = fichero.envio
    anteriores = [
        e for e in envio.solicitud.vigentes(hasta=envio.version) if e.version < envio.version
    ]
    E = Fichero.Estado
    return (
        Fichero.objects.filter(envio__in=anteriores, sha256=fichero.sha256)
        .exclude(estado__in=[E.ERROR, E.DUPLICADO])
        .first()
    )
