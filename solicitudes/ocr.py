"""Texto de cada página, aislando en subprocesos lo que toca contenido no confiable."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings

TIEMPO_LECTURA = 60
TIEMPO_OCR = 180
CONFIANZA_MINIMA = 60
TEXTO_FIABLE = 60


class ErrorLectura(Exception):
    """El mensaje se muestra al gestor."""


def _ejecutar(orden, tiempo):
    # Entorno mínimo: estos procesos no deben heredar claves ni contraseñas.
    entorno = {k: os.environ[k] for k in ("PATH", "TESSDATA_PREFIX", "LANG") if k in os.environ}
    entorno["OMP_THREAD_LIMIT"] = "1"
    try:
        r = subprocess.run(  # noqa: S603
            orden,
            capture_output=True,
            timeout=tiempo,
            env=entorno,
            cwd=settings.BASE_DIR,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as e:
        raise ErrorLectura("Se ha superado el tiempo máximo de proceso") from e
    if r.returncode != 0:
        raise ErrorLectura("No se ha podido procesar el contenido")
    return r.stdout.decode("utf-8", "replace")


def _extraer(*args):
    salida = _ejecutar(
        [sys.executable, "-m", "solicitudes.extraccion", *map(str, args)], TIEMPO_LECTURA
    )
    try:
        resultado = json.loads(salida)
    except ValueError as e:
        raise ErrorLectura("No se ha podido procesar el contenido") from e
    if "error" in resultado:
        raise ErrorLectura(resultado["error"])
    return resultado


def limpiar(texto):
    """PostgreSQL no admite NUL ni sustitutos sueltos."""
    texto = texto.replace("\0", "").replace("\r\n", "\n").replace("\f", "\n")
    return texto.encode("utf-8", "replace").decode().strip()


def numero_paginas(ruta):
    return _extraer("info", ruta)["paginas"]


def firmas(ruta):
    """Firmas electrónicas de un PDF, comprobadas en el subproceso. Ver firmas.py."""
    return _extraer("firmas", ruta)["firmas"]


def firmas_para_validar(ruta):
    """CMS y huella de cada firma, para enviarlas a @firma sin el documento."""
    return _extraer("firmas_cms", ruta)["firmas"]


def imagen_pagina(ruta, numero):
    """PNG de una página, para verla sin abrir el PDF en el navegador."""
    with tempfile.TemporaryDirectory() as carpeta:
        imagen = Path(carpeta) / "pagina.png"
        _extraer("imagen", ruta, numero, imagen)
        return imagen.read_bytes()


def imagen_llm(ruta, numero, lado):
    """JPEG de una página, sin metadatos, o None si no se puede generar."""
    with tempfile.TemporaryDirectory() as carpeta:
        imagen = Path(carpeta) / "pagina.jpg"
        try:
            _extraer("llm", ruta, numero, imagen, lado)
            return imagen.read_bytes()
        except (ErrorLectura, OSError):
            return None


def _reconocer(imagen, psm, *salida):
    orden = ["tesseract", str(imagen), "-", "-l", settings.OCR_IDIOMAS, "--psm", str(psm), *salida]
    return _ejecutar(orden, TIEMPO_OCR)


def _fiable(imagen, psm):
    """Letras y cifras reconocidas con seguridad."""
    total = 0
    for linea in _reconocer(imagen, psm, "tsv").splitlines()[1:]:
        celdas = linea.split("\t")
        if len(celdas) == 12 and float(celdas[10]) >= CONFIANZA_MINIMA:
            total += sum(ch.isalnum() for ch in celdas[11])
    return total


def _enderezar(imagen):
    """Imagen mejor orientada y modo de lectura.

    Tesseract detecta el giro, pero no con poco texto, como en la foto de un DNI.
    """
    inicial = _fiable(imagen, 1)
    if inicial >= TEXTO_FIABLE:
        return imagen, 1
    mejor = (inicial, imagen, 1)
    for grados in (90, 180, 270):
        girada = imagen.with_name(f"{imagen.stem}-{grados}.png")
        _extraer("girar", imagen, grados, girada)
        # Solo se cambia si mejora con claridad: sin texto, todo es ruido.
        if (puntos := _fiable(girada, 3)) > mejor[0] * 1.2 + 3:
            mejor = (puntos, girada, 3)
    return mejor[1:]


def leer_pagina(ruta, numero, carpeta):
    """Devuelve (texto nativo, texto de OCR o None si no hacía falta)."""
    imagen = Path(carpeta) / f"{numero}.png"
    try:
        r = _extraer("pagina", ruta, numero, imagen)
        nativo, reconocido = limpiar(r["texto"]), None
        if r["ocr"]:
            # psm 1: detecta también la orientación de la página.
            origen, psm = _enderezar(imagen) if r.get("imagen") else (imagen, 1)
            reconocido = limpiar(_reconocer(origen, psm))
        return nativo, reconocido
    finally:
        for temporal in Path(carpeta).glob(f"{numero}*.png"):
            if temporal.stem.split("-")[0] == str(numero):
                temporal.unlink()
