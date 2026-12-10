import re
from contextlib import contextmanager
from pathlib import PurePosixPath

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from config.listados import Columna, Listado
from configuracion.models import ConfigAfirma, LimitesSubida
from operacion.conservacion import vence

from . import firmas, formatos, informes, ocr, separacion
from .forms import AportarForm, FiltroForm, InformeForm, SubidaForm, TipoForm
from .ingesta import ErrorIngesta, aportar, ingestar_zip, numero_expediente
from .models import Documento, Fichero, Informe, Solicitud
from .revision import (
    candidatos,
    datos,
    deshacer_reemplazo,
    fijar_tipo,
    quitar_tipo,
    reemplazar,
    revisar,
)
from .revision import corregir_campos as guardar_campos
from .tasks import (
    analizar_documento,
    encolar_validacion,
    generar_informe,
    preparar_analisis,
    procesar_fichero,
)

COLUMNAS_SOLICITUDES = [
    Columna("numero", "Expediente", ("numero",)),
    Columna("tipo", "Tipo", ("tipo__nombre",)),
    Columna("estado", "Estado"),
    Columna("creada", "Creada", ("creada",)),
]


@require_safe
def inicio(request):
    solicitudes = Solicitud.objects.visibles_para(request.user).select_related("tipo")
    filtro = FiltroForm(request.GET)
    if filtro.is_valid():
        datos = filtro.cleaned_data
        if datos["numero"]:
            solicitudes = solicitudes.filter(numero__icontains=datos["numero"])
        if datos["tipo"]:
            solicitudes = solicitudes.filter(tipo=datos["tipo"])
        if datos["estado"]:
            solicitudes = solicitudes.filter(estado=datos["estado"])
    listado = Listado(request, solicitudes, COLUMNAS_SOLICITUDES, "-creada")
    return render(request, "solicitudes/inicio.html", {"listado": listado, "filtro": filtro})


def _demasiado_grande(nombre, solucion):
    maximo = LimitesSubida.actual().max_zip_mb
    return f"{nombre} supera el máximo de {maximo} MB por fichero. {solucion}"


@require_http_methods(["GET", "POST"])
def subir(request):
    form = SubidaForm()
    if request.method == "POST":
        form = SubidaForm(request.POST, request.FILES)
        grandes = getattr(request, "ficheros_grandes", [])
        for nombre in grandes:
            messages.error(request, _demasiado_grande(nombre, "Divídelo en varios ZIP."))
        if form.is_valid():
            sustituir = form.cleaned_data["modo"] == SubidaForm.SUSTITUIR
            sustituidas = set()
            for fichero in form.cleaned_data["ficheros"]:
                try:
                    numero = numero_expediente(fichero.name)
                    # Varios ZIP del mismo expediente a la vez: el segundo se suma al primero.
                    sustituye = sustituir and numero not in sustituidas
                    envio = ingestar_zip(fichero, fichero.name, request.user, sustituye)
                    sustituidas.add(numero)
                except ErrorIngesta as e:
                    messages.error(request, f"{fichero.name}: {e.en_pantalla}")
                else:
                    messages.success(
                        request, f"{envio.solicitud.numero}: recibido (aportación {envio.version})"
                    )
            return redirect("inicio")
        if grandes:
            return redirect("subir")
    return render(request, "solicitudes/subir.html", {"form": form})


@require_safe
def detalle(request, numero):
    solicitud = get_object_or_404(
        Solicitud.objects.visibles_para(request.user).select_related("tipo"), numero=numero
    )
    envios = solicitud.envios.select_related("usuario", "token")
    version = request.GET.get("version", "")
    if version.isascii() and version.isdigit() and len(version) < 9:
        envio = get_object_or_404(envios, version=int(version))
    else:
        envio = envios.first()
    revision = revisar(envio) if envio else None
    ficheros = (
        Fichero.objects.filter(envio__in=revision.envios)
        .select_related("envio", "duplicado_de__envio")
        .annotate(leidas=Count("paginas"))
        .order_by("ruta_original", "envio__version")
        if envio
        else []
    )
    return render(
        request,
        "solicitudes/detalle.html",
        {
            "solicitud": solicitud,
            "envios": envios,
            "envio": envio,
            "ficheros": ficheros,
            "revision": revision,
            "form": AportarForm(),
            "vence": vence(solicitud),
            "informes": solicitud.informes.select_related("usuario"),
            "es_actual": envio is not None and envio == envios.first(),
        },
    )


@require_POST
def aportar_documentos(request, numero):
    solicitud = get_object_or_404(Solicitud.objects.visibles_para(request.user), numero=numero)
    form = AportarForm(request.POST, request.FILES)
    grandes = getattr(request, "ficheros_grandes", [])
    if grandes:
        # Todo o nada: no se guarda una aportación incompleta.
        for nombre in grandes:
            messages.error(request, _demasiado_grande(nombre, "Redúcelo o envíalo aparte."))
    elif not form.is_valid():
        messages.error(request, "Elige al menos un fichero para añadir.")
    else:
        sustituye = form.cleaned_data["modo"] == AportarForm.SUSTITUIR
        try:
            aportar(solicitud, form.cleaned_data["ficheros"], request.user, sustituye)
            messages.success(request, "Documentación recibida")
        except ErrorIngesta as e:
            messages.error(request, e.en_pantalla)
    return redirect("detalle", numero)


def _fichero(request, pk):
    visibles = Solicitud.objects.visibles_para(request.user)
    return get_object_or_404(
        Fichero.objects.select_related("envio__solicitud"),
        pk=pk,
        envio__solicitud__in=visibles,
    )


@require_safe
def texto(request, pk):
    fichero = _fichero(request, pk)
    paginas = Paginator(fichero.paginas.all(), 20).get_page(request.GET.get("pagina"))
    return render(request, "solicitudes/texto.html", {"fichero": fichero, "pagina": paginas})


@require_POST
def reintentar(request, pk):
    fichero = _fichero(request, pk)
    E = Fichero.Estado
    # Sin archivo no hay nada que reintentar: estaba dañado dentro del ZIP.
    reintentable = Fichero.objects.filter(pk=pk, estado__in=[E.ERROR, E.NO_PROCESADO])
    with transaction.atomic():
        aceptado = fichero.se_puede_reintentar and reintentable.update(
            estado=E.PENDIENTE, formato=fichero.detectar_formato(), recuperaciones=0
        )
        if aceptado:
            procesar_fichero.defer(fichero_id=pk)
    if aceptado:
        fichero.envio.solicitud.recalcular_estado()
        messages.success(request, "Se volverá a procesar el fichero")
    else:
        messages.error(request, "Solo se pueden reintentar los ficheros que han fallado.")
    return redirect("detalle", fichero.envio.solicitud.numero)


@require_safe
def pdf(request, pk):
    """Descarga el original. No se abre en línea: es contenido no confiable."""
    fichero = _fichero(request, pk)
    if not fichero.archivo or fichero.estado == Fichero.Estado.NO_PROCESADO:
        raise Http404
    nombre = PurePosixPath(fichero.ruta_original).name
    return _privado(
        FileResponse(
            fichero.archivo.open(),
            as_attachment=True,
            filename=nombre,
            content_type=formatos.TIPOS.get(fichero.formato, "application/octet-stream"),
        )
    )


@require_safe
def pagina(request, pk, numero):
    fichero = _fichero(request, pk)
    if not fichero.archivo or not 1 <= numero <= (fichero.num_paginas or 0):
        raise Http404
    try:
        imagen = ocr.imagen_pagina(fichero.archivo.path, numero)
    except ocr.ErrorLectura as e:
        return HttpResponse(str(e), status=422, content_type="text/plain; charset=utf-8")
    return _privado(HttpResponse(imagen, content_type="image/png"))


def _privado(respuesta):
    respuesta["Cache-Control"] = "private, no-store"
    return respuesta


@require_http_methods(["GET", "POST"])
def separar(request, pk):
    fichero = _fichero(request, pk)
    total = fichero.num_paginas or 0
    # Lo que se recibe sin analizar no tiene páginas que separar.
    if not fichero.documentos.exists() or fichero.estado == Fichero.Estado.SIN_ANALIZAR:
        raise Http404
    confirmar = False
    marcadas = separacion.inicios_actuales(fichero)
    if request.method == "POST":
        valores = request.POST.getlist("inicio")[:total]
        marcadas = sorted({1, *(int(v) for v in valores if re.fullmatch("[0-9]{1,6}", v))})
        try:
            if _separar_documentos(request, fichero, marcadas):
                return redirect("detalle", fichero.envio.solicitud.numero)
        except separacion.NoSePuedeSeparar as e:
            messages.error(request, str(e))
            confirmar = True
    return render(
        request,
        "solicitudes/separar.html",
        {
            "fichero": fichero,
            "solicitud": fichero.envio.solicitud,
            "paginas": range(1, total + 1),
            "marcadas": marcadas,
            "confirmar": confirmar,
        },
    )


def _separar_documentos(request, fichero, inicios):
    with transaction.atomic():
        Fichero.objects.select_for_update().get(pk=fichero.pk)
        documentos = fichero.documentos.select_for_update()
        if any(d.en_curso for d in documentos):
            messages.error(request, EN_CURSO)
            return False
        detectar = "detectar" in request.POST
        if detectar:
            inicios = [1]
        nuevos = separacion.aplicar(
            fichero, inicios, manual=not detectar, confirmar="confirmar" in request.POST
        )
        if detectar and not nuevos:
            # Ya era un solo documento: se analiza de nuevo para detectarlo.
            nuevos = list(fichero.documentos.all())
            for d in nuevos:
                preparar_analisis(d)
        for d in nuevos:
            analizar_documento.defer(documento_id=d.pk)
    fichero.envio.solicitud.recalcular_estado()
    if detectar:
        messages.success(request, "Se volverá a detectar si contiene varios documentos")
    else:
        messages.success(request, f"Documentos en el fichero: {len(inicios)}")
    return True


# --- Documentos


def _documento(request, pk):
    visibles = Solicitud.objects.visibles_para(request.user)
    return get_object_or_404(
        Documento.objects.select_related(
            "fichero__envio__solicitud__tipo",
            "tipo",
            "tipo_manual",
            "corregido_por",
            "reemplazado_por__fichero",
            "reemplazado_usuario",
        ),
        pk=pk,
        fichero__envio__solicitud__in=visibles,
    )


@contextmanager
def _bloqueado(documento):
    """Documento bloqueado y con datos recientes; None si se está analizando."""
    with transaction.atomic():
        actual = Documento.objects.select_for_update().get(pk=documento.pk)
        yield None if actual.en_curso else actual


def _reanalizar(documento):
    """Vuelve a analizarlo. Lo que se recibe sin analizar no tiene contenido que analizar."""
    if documento.sin_analizar:
        return False
    preparar_analisis(documento)
    analizar_documento.defer(documento_id=documento.pk)
    return True


EN_CURSO = "El documento se está analizando. Espera a que termine."
SIN_ANALIZAR = (
    "Este fichero se recibe sin analizar: su tipo se asigna por la extensión y no tiene contenido "
    "que analizar."
)


@require_safe
def documento(request, pk):
    d = _documento(request, pk)
    total = d.fichero.num_paginas or 0
    primera, ultima = d.pagina_inicio or 1, d.pagina_fin or total
    form = TipoForm(d.fichero.envio.solicitud.tipo, initial={"tipo": d.tipo_efectivo})
    return render(
        request,
        "solicitudes/documento.html",
        {
            "documento": d,
            "solicitud": d.fichero.envio.solicitud,
            "datos": datos(d),
            "form": form,
            "paginas": range(primera, ultima + 1),
            "version": d.analisis or "",
            "candidatos": candidatos(d),
            "firmas": [firmas.describir(f) for f in d.fichero.firmas or []],
            "afirma_activa": ConfigAfirma.activa() is not None,
        },
    )


@require_POST
def corregir_tipo(request, pk):
    d = _documento(request, pk)
    solicitud = d.fichero.envio.solicitud
    form = TipoForm(solicitud.tipo, request.POST)
    deshacer = "deshacer" in request.POST
    if not deshacer and not form.is_valid():
        messages.error(request, "Elige uno de los tipos de documento de la lista.")
        return redirect("revisar", pk)
    with _bloqueado(d) as actual:
        if actual is None:
            messages.error(request, EN_CURSO)
        elif deshacer:
            quitar_tipo(actual)
            if _reanalizar(actual):
                messages.success(request, "Se volverá a clasificar el documento")
            else:
                messages.success(request, "Vuelve a tener el tipo que le da su extensión")
        else:
            nuevo = form.cleaned_data["tipo"]
            cambia = nuevo != actual.tipo_efectivo or actual.estado == Documento.Estado.ERROR
            fijar_tipo(actual, nuevo, request.user)
            if cambia and _reanalizar(actual):
                messages.success(request, "Tipo corregido. Se extraerán los datos de nuevo")
            elif cambia:
                messages.success(request, "Tipo corregido")
            else:
                messages.success(request, "Tipo confirmado")
    solicitud.recalcular_estado()
    return redirect("revisar", pk)


@require_POST
def reemplazar_documento(request, pk):
    d = _documento(request, pk)
    if "deshacer" in request.POST:
        deshacer_reemplazo(d)
        messages.success(request, "El documento vuelve a tenerse en cuenta")
    else:
        valor = request.POST.get("por", "")
        valido = valor.isascii() and valor.isdigit() and len(valor) < 19
        otro = Documento.objects.filter(pk=valor).first() if valido else None
        if reemplazar(d, otro, request.user):
            messages.success(request, "Documento marcado como reemplazado")
        else:
            messages.error(
                request, "Elige en la lista el documento de esta solicitud que lo reemplaza."
            )
    return redirect("revisar", pk)


@require_POST
def corregir_campos(request, pk):
    d = _documento(request, pk)
    with _bloqueado(d) as actual:
        if actual is None:
            messages.error(request, EN_CURSO)
        elif request.POST.get("version", "") != str(actual.analisis or ""):
            messages.error(
                request, "El documento se ha analizado de nuevo entretanto. Revisa los datos."
            )
        elif actual.tipo_efectivo is None:
            messages.error(request, "Indica primero el tipo de documento para corregir sus datos.")
        else:
            enviados = {
                clave: (
                    request.POST.get(f"mostrado-{clave}", ""),
                    request.POST[f"campo-{clave}"].replace("\0", "").strip()[:2000],
                    f"deshacer-{clave}" in request.POST,
                )
                for clave in (dato.clave for dato in datos(actual))
                if f"campo-{clave}" in request.POST
            }
            cambios = guardar_campos(actual, enviados, request.user)
            messages.success(
                request, "Correcciones guardadas" if cambios else "No había cambios que guardar."
            )
    return redirect("revisar", pk)


@require_POST
def analizar(request, pk):
    d = _documento(request, pk)
    solicitud = d.fichero.envio.solicitud
    with _bloqueado(d) as actual:
        if actual is None:
            messages.error(request, EN_CURSO)
        elif _reanalizar(actual):
            messages.success(request, "Se volverá a analizar el documento")
        else:
            messages.error(request, SIN_ANALIZAR)
    solicitud.recalcular_estado()
    return redirect("revisar", pk)


@require_POST
def validar_firmas(request, pk):
    d = _documento(request, pk)
    if not ConfigAfirma.activa():
        messages.error(request, "La validación con @firma no está activada.")
    elif not d.fichero.firmas:
        messages.error(request, "Este documento no tiene firmas electrónicas que validar.")
    else:
        encolar_validacion(d.fichero)
        messages.success(request, "Se validarán las firmas con @firma")
    return redirect("revisar", pk)


@require_POST
def analizar_todo(request, numero):
    solicitud = get_object_or_404(Solicitud.objects.visibles_para(request.user), numero=numero)
    cuantos = 0
    for d in Documento.objects.filter(fichero__envio__in=solicitud.vigentes()):
        with _bloqueado(d) as actual:
            if actual and _reanalizar(actual):
                cuantos += 1
    solicitud.recalcular_estado()
    messages.success(request, f"Se volverán a analizar {cuantos} documentos")
    return redirect("detalle", numero)


# --- Informes


@require_POST
def generar(request, numero):
    solicitud = get_object_or_404(Solicitud.objects.visibles_para(request.user), numero=numero)
    try:
        with transaction.atomic():
            nuevo = informes.preparar(solicitud, request.user)
            generar_informe.defer(informe_id=nuevo.pk)
    except informes.NoSePuedeGenerar as e:
        messages.error(request, str(e))
        return redirect("detalle", numero)
    return redirect("informe", nuevo.pk)


def _informe(request, pk):
    visibles = Solicitud.objects.visibles_para(request.user)
    return get_object_or_404(
        Informe.objects.select_related("solicitud__tipo", "envio", "usuario", "editado_por"),
        pk=pk,
        solicitud__in=visibles,
    )


@require_http_methods(["GET", "POST"])
def informe(request, pk):
    i = _informe(request, pk)
    form = InformeForm(initial={"texto": i.texto, "edicion": i.edicion})
    if request.method == "POST":
        form = InformeForm(request.POST)
        if i.estado != Informe.Estado.LISTO:
            messages.error(request, "El informe se podrá editar cuando termine de generarse.")
            return redirect("informe", pk)
        if form.is_valid():
            edicion = form.cleaned_data["edicion"]
            guardado = Informe.objects.filter(
                pk=pk, estado=Informe.Estado.LISTO, edicion=edicion
            ).update(
                texto=form.cleaned_data["texto"],
                edicion=edicion + 1,
                editado_por=request.user,
                editado=timezone.now(),
            )
            if guardado:
                messages.success(request, "Informe guardado")
                return redirect("informe", pk)
            messages.error(
                request,
                "Otra persona ha modificado el informe. Tu texto sigue en el formulario: "
                "cópialo, recarga la página y aplica tus cambios.",
            )
    return render(
        request,
        "solicitudes/informe.html",
        {
            "informe": i,
            "form": form,
            "desactualizado": informes.desactualizado(i),
            "sin_respaldo": informes.datos_sin_respaldo(i),
            "tabla": informes.tabla(i.datos),
            "tabla_texto": informes.tabla_texto(i.datos),
            "otros": i.solicitud.informes.all(),
        },
    )


@require_POST
def reintentar_informe(request, pk):
    i = _informe(request, pk)
    with transaction.atomic():
        Solicitud.objects.select_for_update().get(pk=i.solicitud_id)
        en_curso = [Informe.Estado.PENDIENTE, Informe.Estado.GENERANDO]
        libre = not i.solicitud.informes.filter(estado__in=en_curso).exists()
        aceptado = libre and Informe.objects.filter(pk=pk, estado=Informe.Estado.ERROR).update(
            estado=Informe.Estado.PENDIENTE, recuperaciones=0
        )
        if aceptado:
            generar_informe.defer(informe_id=pk)
    if not aceptado:
        messages.error(
            request, "Solo se puede reintentar un informe que ha fallado, si no hay otro en curso."
        )
    return redirect("informe", pk)
