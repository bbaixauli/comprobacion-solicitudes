import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from config import formato
from cuentas.permisos import solo_admin

from . import imagenes
from .contraste import comprobar
from .forms import AparienciaForm, contrastes_insuficientes
from .models import Apariencia

log = logging.getLogger(__name__)
CACHE_LARGA = "public, max-age=31536000, immutable"
# Aunque un SVG se abra directamente, no ejecuta nada.
CSP_IMAGEN = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


@login_not_required
@require_safe
def tema_css(request):
    """Valores de los tokens. Pública: la necesita también la pantalla de acceso."""
    apariencia = Apariencia.para_mostrar()
    r = HttpResponse(apariencia.css(), content_type="text/css; charset=utf-8")
    # Con la versión en la dirección, cambiarla cambia la URL: se puede guardar para siempre.
    r["Cache-Control"] = CACHE_LARGA if request.GET.get("v") == apariencia.version() else "no-cache"
    return r


@login_not_required
@require_safe
def imagen(request, archivo):
    apariencia = Apariencia.actual()
    ruta = imagenes.ruta(archivo)
    if ruta is None or archivo not in (apariencia.logo, apariencia.favicon) or not ruta.exists():
        raise Http404
    r = FileResponse(ruta.open("rb"), content_type=imagenes.TIPOS[archivo.rsplit(".", 1)[1]])
    r["Content-Security-Policy"] = CSP_IMAGEN
    r["Content-Disposition"] = "inline"
    r["Cache-Control"] = CACHE_LARGA  # el nombre es la huella del contenido
    return r


@solo_admin
@require_http_methods(["GET", "POST"])
def configurar(request):
    apariencia = Apariencia.actual()
    if request.method == "POST":
        form = AparienciaForm(request.POST, request.FILES, instance=apariencia)
        if form.is_valid():
            guardada = form.save()
            log.info("Apariencia guardada por el usuario %s", request.user.pk)
            messages.success(request, "Apariencia guardada")
            if malos := contrastes_insuficientes(guardada):
                lista = "; ".join(
                    f"{r.descripcion} ({formato.numero(r.valor, 2)}:1)" for r in malos
                )
                messages.warning(
                    request,
                    f"Se ha guardado, pero {len(malos)} combinaci"
                    f"{'ón no alcanza' if len(malos) == 1 else 'ones no alcanzan'} el contraste "
                    f"que exige la accesibilidad: {lista}.",
                )
            return redirect("apariencia")
        apariencia = Apariencia.actual()  # el formulario no válido puede haberla modificado
    else:
        form = AparienciaForm(instance=apariencia)
    return render(
        request,
        "apariencia/configurar.html",
        {"form": form, "apariencia": apariencia, "contrastes": comprobar(apariencia.colores())},
    )


@solo_admin
@require_http_methods(["GET", "POST"])
def restablecer(request):
    if request.method == "POST":
        apariencia = Apariencia.actual()
        apariencia.restablecer()
        apariencia.save()
        log.info("Apariencia restablecida por el usuario %s", request.user.pk)
        messages.success(request, "Colores, fuentes e imágenes restablecidos")
        return redirect("apariencia")
    return render(request, "apariencia/restablecer.html")
