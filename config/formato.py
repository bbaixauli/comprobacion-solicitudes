"""Formatos de fecha, hora y número del manual de estilos (§7.3).

- Fecha 19/11/2026; larga, 19 de noviembre de 2026; hora 09:05, en 24 horas.
- Números con coma decimal y punto de millares a partir de 10.000 (1234 y 12.345).
- Importes siempre con dos decimales, punto de millares y euro: 1.250,00 €.
- Porcentajes con espacio: 21 %.

Se usan en las plantillas mediante los filtros de `config/filtros.py`. No se activa
USE_THOUSAND_SEPARATOR: pondría puntos también en los identificadores de las URL y formularios.
La API y las exportaciones para otros programas siguen en formato ISO.
"""

import datetime
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)  # fmt: skip
_FECHA_ISO = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_NUMERO = re.compile(r"\A-?[0-9]+(\.[0-9]+)?\Z")


def _decimal(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, float):
        valor = repr(valor)
    try:
        d = Decimal(str(valor))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _agrupar(entero, desde):
    if len(entero) < desde:
        return entero
    grupos = []
    while entero:
        grupos.insert(0, entero[-3:])
        entero = entero[:-3]
    return ".".join(grupos)


def numero(valor, decimales=None, *, millares_desde=5):
    """1234,5 · 12.345 · -0,25. Lo que no es un número se devuelve tal cual."""
    d = _decimal(valor)
    if d is None:
        return "" if valor is None else str(valor)
    if decimales is not None:
        d = d.quantize(Decimal(1).scaleb(-decimales), ROUND_HALF_UP)
    texto = format(d, "f")
    signo = "-" if texto.startswith("-") else ""
    entero, _, fraccion = texto.lstrip("-").partition(".")
    if signo and not entero.strip("0") and not fraccion.strip("0"):
        signo = ""  # -0,00 no tiene sentido
    resultado = signo + _agrupar(entero, millares_desde)
    return f"{resultado},{fraccion}" if fraccion else resultado


def moneda(valor):
    """1.250,00 €"""
    if _decimal(valor) is None:
        return "" if valor is None else str(valor)
    return f"{numero(valor, 2, millares_desde=4)}\N{NO-BREAK SPACE}€"


def porcentaje(valor, decimales=0):
    """21 %"""
    if _decimal(valor) is None:
        return "" if valor is None else str(valor)
    return f"{numero(valor, decimales)}\N{NO-BREAK SPACE}%"


def _local(valor):
    if isinstance(valor, datetime.datetime) and timezone.is_aware(valor):
        return timezone.localtime(valor)
    return valor


def fecha(valor):
    """19/11/2026"""
    if not isinstance(valor, datetime.date):
        return "" if valor is None else str(valor)
    return f"{_local(valor):%d/%m/%Y}"


def fecha_larga(valor):
    """19 de noviembre de 2026"""
    if not isinstance(valor, datetime.date):
        return "" if valor is None else str(valor)
    valor = _local(valor)
    return f"{valor.day} de {MESES[valor.month - 1]} de {valor.year}"


def hora(valor, segundos=False):
    """09:05, o 09:05:30 con segundos."""
    if not isinstance(valor, (datetime.datetime, datetime.time)):
        return "" if valor is None else str(valor)
    return f"{_local(valor):%H:%M:%S}" if segundos else f"{_local(valor):%H:%M}"


def fecha_hora(valor, segundos=False):
    """19/11/2026 09:05"""
    if not isinstance(valor, datetime.datetime):
        return fecha(valor)
    return f"{fecha(valor)} {hora(valor, segundos)}"


def dato(valor, tipo):
    """Valor de un campo extraído, guardado en forma canónica, tal como lo lee una persona.

    Lo que no está en forma canónica (un dato con problema) se muestra tal cual. El resultado
    lo vuelven a entender los validadores si la persona lo corrige.
    """
    if not isinstance(valor, str):
        return valor
    if tipo == "fecha" and _FECHA_ISO.match(valor):
        try:
            return fecha(datetime.date.fromisoformat(valor))
        except ValueError:
            return valor
    if tipo in ("importe", "numero") and _NUMERO.match(valor):
        return moneda(valor) if tipo == "importe" else numero(valor)
    return valor
