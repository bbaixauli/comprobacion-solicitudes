"""Formatos que se procesan, reconocidos por contenido. Sin Django: lo usa el subproceso."""

TIPOS = {
    "pdf": "application/pdf",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "tiff": "image/tiff",
    "webp": "image/webp",
    "heif": "image/heic",
}
BYTES = 1024
_HEIF = {b"heic", b"heix", b"heim", b"heis", b"mif1", b"msf1"}


# Firma que deben tener los ficheros que se reciben sin analizar, si se conoce. Un .ite es un ZIP.
FIRMAS = {"ite": (b"PK\x03\x04",)}


def encaja(extension, cabecera):
    """Si el contenido corresponde a la extensión; sin firma conocida, se acepta."""
    firmas = FIRMAS.get(extension)
    return firmas is None or cabecera.startswith(firmas)


def detectar(cabecera):
    """Formato según los primeros bytes, o cadena vacía si no se admite."""
    if cabecera.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if cabecera.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if cabecera.startswith((b"II*\0", b"MM\0*")):
        return "tiff"
    if cabecera.startswith(b"RIFF") and cabecera[8:12] == b"WEBP":
        return "webp"
    if cabecera[4:8] == b"ftyp" and cabecera[8:12] in _HEIF:
        return "heif"
    # Un PDF puede llevar algo antes de su cabecera.
    if b"%PDF-" in cabecera[:BYTES]:
        return "pdf"
    return ""
