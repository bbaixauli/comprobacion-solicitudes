"""Filtros de plantilla con los formatos del manual (§7.3). Disponibles sin {% load %}."""

from django import template

from . import formato

register = template.Library()

register.filter("numero", formato.numero)
register.filter("moneda", formato.moneda)
register.filter("porcentaje", formato.porcentaje)
register.filter("dato", formato.dato)
register.filter("fecha", formato.fecha, expects_localtime=True)
register.filter("fecha_larga", formato.fecha_larga, expects_localtime=True)


@register.filter(expects_localtime=True)
def hora(valor, segundos=""):
    return formato.hora(valor, segundos == "segundos")


@register.filter(expects_localtime=True)
def fecha_hora(valor, segundos=""):
    """{{ x|fecha_hora }} o, donde importa el segundo, {{ x|fecha_hora:"segundos" }}."""
    return formato.fecha_hora(valor, segundos == "segundos")
