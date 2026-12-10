"""Busca en un texto NIF, IBAN, fechas e importes que no figuran en sus fuentes."""

import re
from decimal import Decimal

from .validadores import MESES, ValorInvalido, fecha, numero, sin_acentos

_MESES = "|".join(sorted(MESES, key=len, reverse=True))
# Longitudes acotadas: sin ellas, un texto hostil haría el coste cuadrático.
_CIFRA = r"(?<![0-9])[0-9](?:[0-9.,]{0,18}[0-9])?"
# En orden: lo reconocido por uno no lo mira el siguiente.
PATRONES = [
    ("expediente", re.compile(r"(?<![\w-])[0-9]{4}-[A-Za-z0-9_]{6}-[0-9]{6}(?![\w-])")),
    ("IBAN", re.compile(r"\b[A-Z]{2}[0-9]{2}(?:[ -]?[0-9]{4}){3,7}(?:[ -]?[0-9]{1,3})?\b")),
    (
        "NIF",
        re.compile(
            r"\b(?:[0-9]{1,2}\.[0-9]{3}\.[0-9]{3}|[0-9]{8})[ -]?[A-Z]\b"
            r"|\b[0-9]{8}-?[a-z]\b"
            r"|\b[XYZ][ -]?[0-9]{7}[ -]?[A-Z]\b"
            r"|\b[A-HJ-NP-SUVW][ -]?[0-9]{7}[ -]?[0-9A-J]\b"
        ),
    ),
    (
        "fecha",
        re.compile(
            r"\b[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}\b"
            r"|\b[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{4}\b"
            rf"|\b[0-9]{{1,2}}\s*(?:de\s+|d['’]\s*)?(?:{_MESES})\s+(?:del?\s+)?[0-9]{{4}}\b",
            re.I,
        ),
    ),
    (
        "importe",
        re.compile(
            rf"€\s*{_CIFRA}|{_CIFRA}\s*(?:€|euros?\b|eur\b)"
            r"|(?<![\w.,])[0-9]{1,3}(?:\.[0-9]{3}){1,5}(?:,[0-9]{1,6})?(?![\w])"
            r"|(?<![\w.,])[0-9]{1,15},[0-9]{1,6}(?![\w])",
            re.I,
        ),
    ),
]
_NUMERO = re.compile(_CIFRA)


def _canonico(clase, literal):
    if clase == "expediente":
        return literal  # el código del tipo distingue mayúsculas: URB_01 y urb_01 son distintos
    try:
        if clase == "fecha":
            return fecha(literal)
        if clase == "importe":
            return _decimal(literal)
    except ValorInvalido:
        pass
    return re.sub(r"[\s.-]", "", literal).upper()


def _decimal(literal):
    return Decimal(numero(literal)).normalize()


def _buscar(texto):
    # Solo se quitan acentos de las letras: conserva posiciones y mayúsculas.
    texto = "".join(sin_acentos(c) if c.isalpha() and not c.isascii() and c.islower() else c
                    for c in texto)  # fmt: skip
    for clase, patron in PATRONES:
        for m in patron.finditer(texto):
            yield clase, m[0].strip()
        texto = patron.sub(" ; ", texto)


def sin_respaldo(texto, fuente):
    """Datos de `texto` que no están en `fuente`, aunque se escriban de otra forma."""
    conocidos = {(clase, _canonico(clase, literal)) for clase, literal in _buscar(fuente)}
    for m in _NUMERO.finditer(fuente):
        try:
            conocidos.add(("importe", _decimal(m[0])))
        except ValorInvalido:
            continue
    return list(
        dict.fromkeys(
            f"{clase} {literal}"
            for clase, literal in _buscar(texto)
            if (clase, _canonico(clase, literal)) not in conocidos
        )
    )
