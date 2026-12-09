"""Logo y favicon subidos por un administrador. Se tratan como no confiables.

No se decodifican en el proceso web: se reconocen por su firma y, el SVG, analizando el XML con
defusedxml. Se guardan con el nombre de su huella y se sirven con una política que impide
ejecutar nada aunque se abran directamente.
"""

import hashlib
import re
from pathlib import Path

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from django.conf import settings

MAX_BYTES = 512 * 1024
TIPOS = {"svg": "image/svg+xml", "png": "image/png", "webp": "image/webp"}
NOMBRE = re.compile(r"\A[0-9a-f]{64}\.(svg|png|webp)\Z")
# Elementos que pueden ejecutar código o cargar otros contenidos.
PROHIBIDOS = {"script", "foreignobject", "iframe", "embed", "object", "audio", "video", "image"}


class ImagenNoValida(Exception):
    pass


def carpeta():
    return Path(settings.MEDIA_ROOT) / "apariencia"


def _local(nombre):
    return nombre.rsplit("}", 1)[-1].lower()


def _referencia_externa(valor):
    """Una referencia que no apunta dentro del propio SVG."""
    valor = valor.strip()
    if not valor:
        return False
    return not valor.startswith("#")


def _comprobar_svg(datos):
    try:
        raiz = ElementTree.fromstring(datos, forbid_dtd=True)
    except (ElementTree.ParseError, DefusedXmlException, ValueError) as e:
        raise ImagenNoValida("El SVG está dañado o no se puede leer. Expórtalo de nuevo.") from e
    if _local(raiz.tag) != "svg":
        raise ImagenNoValida("No es un SVG.")
    for elemento in raiz.iter():
        nombre = _local(elemento.tag)
        if nombre in PROHIBIDOS:
            raise ImagenNoValida(
                f"El SVG no puede contener «{nombre}». Expórtalo de nuevo solo con formas."
            )
        if nombre == "style" and re.search(r"@import|url\(\s*['\"]?(?!#)", elemento.text or ""):
            raise ImagenNoValida("El SVG no puede cargar recursos externos.")
        for atributo, valor in elemento.attrib.items():
            local = _local(atributo)
            if local.startswith("on"):
                raise ImagenNoValida("El SVG no puede contener código. Expórtalo de nuevo sin él.")
            if local == "href" and _referencia_externa(valor):
                raise ImagenNoValida("El SVG no puede enlazar recursos externos.")
            if re.search(r"url\(\s*['\"]?(?!#)", valor) or "javascript:" in valor.lower():
                raise ImagenNoValida("El SVG no puede cargar recursos externos.")


def tipo(datos):
    if datos.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    inicio = datos[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if inicio.startswith(b"<svg") or inicio.startswith(b"<?xml"):
        return "svg"
    return None


def guardar(fichero):
    """Valida el fichero subido y lo guarda. Devuelve el nombre en disco: «<huella>.<ext>»."""
    if fichero.size > MAX_BYTES:
        raise ImagenNoValida(
            f"La imagen supera el máximo de {MAX_BYTES // 1024} KB. Redúcela o usa un SVG."
        )
    datos = fichero.read(MAX_BYTES + 1)
    if len(datos) > MAX_BYTES:
        raise ImagenNoValida(
            f"La imagen supera el máximo de {MAX_BYTES // 1024} KB. Redúcela o usa un SVG."
        )
    extension = tipo(datos)
    if extension is None:
        raise ImagenNoValida("Sube una imagen SVG, PNG o WebP.")
    if extension == "svg":
        _comprobar_svg(datos)
    nombre = f"{hashlib.sha256(datos).hexdigest()}.{extension}"
    destino = carpeta() / nombre
    if not destino.exists():
        carpeta().mkdir(parents=True, exist_ok=True)
        temporal = destino.with_suffix(".tmp")
        temporal.write_bytes(datos)
        temporal.replace(destino)
    return nombre


def ruta(nombre):
    """Ruta en disco de una imagen guardada, o None si el nombre no es de los nuestros."""
    if not NOMBRE.match(nombre or ""):
        return None
    return carpeta() / nombre
