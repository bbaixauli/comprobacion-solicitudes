from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import SuspiciousOperation
from django.db.models import Count
from django.http import JsonResponse
from django.http.multipartparser import MultiPartParserError
from django.http.request import UnreadablePostError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from auditoria.registro import registrar
from config.listados import Columna, Listado
from configuracion.models import LimitesSubida
from cuentas.permisos import solo_admin
from solicitudes.ingesta import ErrorIngesta, ingestar_zip, numero_expediente
from solicitudes.models import Envio

from . import limites
from .autenticacion import con_token, error
from .forms import ConfigForm, TokenForm
from .models import ConfigAPI, TokenAPI

MARGEN = 1024 * 1024  # cabeceras y campos del formulario


def _datos(envio, token):
    """Estado de un envío. Sin nombres ni contenido de documentos."""
    return {
        # Solo se puede consultar lo propio.
        "id": envio.pk if envio.token_id == token.pk else None,
        "expediente": envio.solicitud.numero,
        "aportacion": envio.version,
        "sha256": envio.sha256,
        "estado": envio.estado,
        "error": envio.error,
        "ficheros": {
            f["estado"]: f["n"]
            for f in envio.ficheros.values("estado").annotate(n=Count("pk")).order_by("estado")
        },
    }


@con_token
@require_POST
def envios(request):
    token = request.token_api
    config = ConfigAPI.actual()
    if motivo := limites.saturado(config):
        return error(503, "saturado", motivo, 300)
    maximo = LimitesSubida.actual().max_zip_mb
    try:
        largo = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        largo = 0
    if largo > maximo * 1024 * 1024 + MARGEN:
        return error(413, "demasiado_grande", f"El ZIP supera {maximo} MB")
    try:
        ficheros = request.FILES.getlist("fichero")
        otros = len(request.FILES) - ("fichero" in request.FILES)
        modo = request.POST.get("modo", "anadir")
    except (MultiPartParserError, UnreadablePostError, SuspiciousOperation, OSError):
        return error(400, "peticion_incompleta", "No se ha recibido la petición completa")
    if getattr(request, "ficheros_grandes", []):
        return error(413, "demasiado_grande", f"El ZIP supera {maximo} MB")
    if len(ficheros) != 1 or otros or getattr(request, "ficheros_de_mas", False):
        return error(400, "fichero_obligatorio", "Envía un ZIP en el campo «fichero»")
    if modo not in ("anadir", "sustituir"):
        return error(400, "modo_no_valido", "El modo es «anadir» o «sustituir»")
    return _recibir(request, token, ficheros[0], modo == "sustituir")


def _recibir(request, token, fichero, sustituye):
    expediente = ""
    try:
        expediente = numero_expediente(fichero.name)
        if sustituye and not token.puede_sustituir:
            raise PermisoDenegado("sustituir_no_permitido", "Este token no puede sustituir")
        if not token.admite_tipo(expediente[5:11]):
            raise PermisoDenegado("tipo_no_permitido", "Tipo de expediente no permitido")
        envio, nuevo = ingestar_zip(
            fichero, fichero.name, token=token, sustituye=sustituye, request=request,
            reutilizar=True,
        )  # fmt: skip
    except PermisoDenegado as e:
        _rechazado(request, token, expediente, e.codigo)
        return error(403, e.codigo, str(e))
    except ErrorIngesta as e:
        _rechazado(request, token, expediente, "zip_no_valido")
        return error(422, "zip_no_valido", str(e))
    if not nuevo:
        registrar("API: envío repetido", request=request, expediente=expediente, nombre=str(token))
    return JsonResponse(
        _datos(envio, token) | {"repetido": not nuevo}, status=201 if nuevo else 200
    )


class PermisoDenegado(Exception):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo = codigo


def _rechazado(request, token, expediente, codigo):
    registrar(
        "API: envío rechazado", request=request, expediente=expediente, detalle=codigo,
        nombre=str(token),
    )  # fmt: skip


@con_token
@require_http_methods(["GET"])
def envio(request, pk):
    e = Envio.objects.filter(pk=pk, token=request.token_api).select_related("solicitud").first()
    if e is None:
        return error(404, "no_existe", "No existe ese envío")
    return JsonResponse(_datos(e, request.token_api))


# --- Administración


COLUMNAS = [
    Columna("nombre", "Nombre", ("nombre",)),
    Columna("inicio", "Empieza por"),
    Columna("estado", "Estado"),
    Columna("caduca", "Caduca", ("caduca",)),
    Columna("sustituir", "Puede sustituir"),
    Columna("tipos", "Tipos"),
    Columna("redes", "Direcciones"),
    Columna("uso", "Último uso"),
    Columna("acciones", "Acciones"),
]


@solo_admin
@require_http_methods(["GET", "POST"])
def tokens(request):
    form = ConfigForm(request.POST or None, instance=ConfigAPI.actual())
    if request.method == "POST":
        form = ConfigForm(request.POST, instance=ConfigAPI.actual())
        if form.is_valid():
            form.save()
            messages.success(request, "Configuración guardada")
            return redirect("tokens")
    listado = Listado(request, TokenAPI.objects.prefetch_related("tipos"), COLUMNAS, "nombre")
    return render(request, "api/tokens.html", {"form": form, "listado": listado})


@solo_admin
@require_http_methods(["GET", "POST"])
def token_nuevo(request):
    maximo = ConfigAPI.actual().max_dias
    form = TokenForm(
        request.POST or None,
        max_dias=maximo,
        initial={"caduca": timezone.localdate() + timedelta(days=min(365, maximo))},
    )
    clave = None
    if request.method == "POST" and form.is_valid():
        clave = form.instance.generar()
        form.instance.creado_por = request.user
        form.save()
    # Se muestra en esta respuesta y no se guarda: no hay otra forma de volver a verla.
    return render(
        request, "api/token_nuevo.html", {"form": form, "clave": clave, "token": form.instance}
    )


@solo_admin
@require_POST
def token_revocar(request, pk):
    token = get_object_or_404(TokenAPI, pk=pk)
    TokenAPI.objects.filter(pk=pk, revocado=None).update(revocado=timezone.now())
    messages.success(request, f"«{token.nombre}» revocado: ya no funciona")
    return redirect("tokens")
