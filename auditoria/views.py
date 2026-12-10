from django import forms
from django.shortcuts import render
from django.views.decorators.http import require_safe

from config.listados import Columna, Listado
from cuentas.permisos import solo_admin

from .models import Evento


class FiltroForm(forms.Form):
    usuario = forms.CharField(required=False)
    expediente = forms.CharField(required=False)
    accion = forms.CharField(label="Acción", required=False)
    # Un campo de tipo date solo admite el formato ISO, sea cual sea el idioma.
    desde = forms.DateField(required=False, widget=forms.DateInput({"type": "date"}, "%Y-%m-%d"))
    hasta = forms.DateField(required=False, widget=forms.DateInput({"type": "date"}, "%Y-%m-%d"))


COLUMNAS = [
    Columna("fecha", "Fecha", ("fecha",)),
    Columna("usuario", "Usuario", ("nombre",)),
    Columna("ip", "IP"),
    Columna("accion", "Acción", ("accion",)),
    Columna("expediente", "Expediente", ("expediente",)),
    Columna("objeto", "Objeto"),
    Columna("detalle", "Detalle"),
]


@solo_admin
@require_safe
def auditoria(request):
    eventos = Evento.objects.all()
    filtro = FiltroForm(request.GET)
    if filtro.is_valid():
        d = filtro.cleaned_data
        for campo, busqueda in (
            ("usuario", "nombre__icontains"), ("expediente", "expediente__icontains"),
            ("accion", "accion__icontains"), ("desde", "fecha__date__gte"),
            ("hasta", "fecha__date__lte"),
        ):  # fmt: skip
            if d[campo]:
                eventos = eventos.filter(**{busqueda: d[campo]})
    listado = Listado(request, eventos, COLUMNAS, "-fecha")
    return render(request, "auditoria/auditoria.html", {"listado": listado, "filtro": filtro})
