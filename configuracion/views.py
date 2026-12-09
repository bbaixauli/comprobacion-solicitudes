import logging

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, ProtectedError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from auditoria.registro import registrar
from config.listados import Columna, Listado
from config.tls import CANoValida
from cuentas.permisos import solo_admin

from . import afirma, excel, llm
from .forms import (
    CamposFormSet,
    ClonarForm,
    ConfigAfirmaForm,
    ConfigLLMForm,
    EsperadosFormSet,
    ImportarForm,
    LimitesForm,
    TipoDocumentoForm,
    TipoExpedienteForm,
)
from .models import ConfigAfirma, ConfigLLM, LimitesSubida, TipoDocumento, TipoExpediente

log = logging.getLogger(__name__)
formulario = require_http_methods(["GET", "POST"])


def _registrar(request, accion, objeto):
    log.info(
        "%s %s %s por el usuario %s", accion, type(objeto).__name__, objeto.pk, request.user.pk
    )


def _editar(request, objeto, Formulario, Filas, plantilla, destino):
    form = Formulario(request.POST or None, instance=objeto)
    filas = Filas(request.POST or None, instance=form.instance, prefix="filas")
    if request.method == "POST":
        # Se validan ambos para mostrar todos los errores a la vez.
        validos = [form.is_valid(), filas.is_valid()]
        if all(validos):
            with transaction.atomic():
                guardado = form.save()
                filas.save()
            _registrar(request, "Guardado", guardado)
            messages.success(request, "Cambios guardados")
            return redirect(destino, guardado.pk)
        # Un formulario no válido puede haber modificado el objeto en memoria.
        if objeto is not None:
            objeto = type(objeto).objects.get(pk=objeto.pk)
    return render(request, plantilla, {"form": form, "filas": filas, "objeto": objeto})


def _borrar(request, objeto, volver, en_uso):
    if request.method == "POST":
        pk = objeto.pk
        try:
            objeto.delete()
        except ProtectedError:
            messages.error(request, en_uso)
        else:
            objeto.pk = pk
            _registrar(request, "Borrado", objeto)
            messages.success(request, f"«{objeto}» borrado")
        return redirect(volver)
    return render(
        request,
        "configuracion/borrar.html",
        {"objeto": objeto, "volver": volver, "tipo": objeto._meta.verbose_name},
    )


def _borrar_varios(request, modelo, volver, uno, accion, en_uso):
    """Borra los seleccionados que se pueda; los que están en uso se quedan y se avisa.

    Con GET se pide confirmación, como al borrar uno. Cada borrado se audita por separado.
    """
    datos = request.POST if request.method == "POST" else request.GET
    ids = {int(v) for v in datos.getlist("id") if v.isascii() and v.isdigit()}
    objetos = list(modelo.objects.filter(pk__in=ids))
    if not objetos:
        messages.error(request, "Marca al menos un tipo para borrarlo.")
        return redirect(volver)
    if request.method != "POST":
        return render(
            request,
            "configuracion/borrar_varios.html",
            {"objetos": objetos, "volver": volver, "titulo": modelo._meta.verbose_name_plural},
        )
    borrados, en_uso_lista = 0, []
    for objeto in objetos:
        pk, nombre = objeto.pk, str(objeto)
        try:
            # Borrado y registro juntos: no hay borrados sin rastro.
            with transaction.atomic():
                objeto.delete()
                # Mismo objeto que al borrar uno: «expediente_borrar/5».
                registrar(accion, request.user, request, objeto=f"{uno}/{pk}", detalle=nombre[:200])
        except ProtectedError:
            en_uso_lista.append(nombre)
            continue
        objeto.pk = pk
        _registrar(request, "Borrado", objeto)
        borrados += 1
    if borrados:
        messages.success(request, f"Tipos borrados: {borrados}")
    if en_uso_lista:
        lista = "; ".join(en_uso_lista)
        messages.error(request, f"No se han borrado {len(en_uso_lista)} ({en_uso}): {lista}")
    return redirect(volver)


@solo_admin
@require_safe
def administracion(request):
    return render(request, "configuracion/administracion.html")


# --- Tipos de expediente


COLUMNAS_EXPEDIENTES = [
    Columna("codigo", "Código", ("codigo",)),
    Columna("nombre", "Nombre", ("nombre",)),
    Columna("documentos", "Documentos", ("num_documentos",), "num"),
    Columna("prompt", "Prompt"),
    Columna("estado", "Estado", ("activo",)),
]
COLUMNAS_DOCUMENTOS = [
    Columna("nombre", "Nombre", ("nombre",)),
    Columna("campos", "Campos", ("num_campos",), "num"),
    Columna("usos", "Expedientes que lo usan", ("num_usos",), "num"),
]


@solo_admin
@require_safe
def expedientes(request):
    tipos = TipoExpediente.objects.annotate(num_documentos=Count("esperados"))
    listado = Listado(request, tipos, COLUMNAS_EXPEDIENTES, "codigo")
    return render(request, "configuracion/expedientes.html", {"listado": listado})


@solo_admin
@formulario
def expediente(request, pk=None):
    objeto = get_object_or_404(TipoExpediente, pk=pk) if pk else None
    return _editar(
        request,
        objeto,
        TipoExpedienteForm,
        EsperadosFormSet,
        "configuracion/expediente.html",
        "expediente",
    )


@solo_admin
@formulario
def expediente_clonar(request, pk):
    original = get_object_or_404(TipoExpediente, pk=pk)
    form = ClonarForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        copia = original.clonar(**form.cleaned_data)
        _registrar(request, "Clonado", copia)
        messages.success(request, "Copia creada como inactiva: revísala y actívala")
        return redirect("expediente", copia.pk)
    return render(request, "configuracion/clonar.html", {"form": form, "objeto": original})


@solo_admin
@formulario
def expediente_borrar(request, pk):
    return _borrar(
        request,
        get_object_or_404(TipoExpediente, pk=pk),
        "expedientes",
        "No se puede borrar porque hay solicitudes de este tipo. Si ya no se usa, desactívalo.",
    )


@solo_admin
@formulario
def expedientes_borrar(request):
    return _borrar_varios(
        request,
        TipoExpediente,
        "expedientes",
        "expediente_borrar",
        "borrar tipo de expediente",
        "hay solicitudes de esos tipos; si ya no se usan, desactívalos",
    )


# --- Tipos de documento


@solo_admin
@require_safe
def documentos(request):
    tipos = TipoDocumento.objects.annotate(
        num_campos=Count("campos", distinct=True), num_usos=Count("esperados", distinct=True)
    )
    listado = Listado(request, tipos, COLUMNAS_DOCUMENTOS, "nombre")
    return render(request, "configuracion/documentos.html", {"listado": listado})


@solo_admin
@formulario
def documento(request, pk=None):
    objeto = get_object_or_404(TipoDocumento, pk=pk) if pk else None
    return _editar(
        request,
        objeto,
        TipoDocumentoForm,
        CamposFormSet,
        "configuracion/documento.html",
        "documento",
    )


@solo_admin
@formulario
def documento_borrar(request, pk):
    return _borrar(
        request,
        get_object_or_404(TipoDocumento, pk=pk),
        "documentos",
        "No se puede borrar porque lo espera algún tipo de expediente o tiene correcciones "
        "guardadas. Quítalo antes de los tipos de expediente que lo esperan.",
    )


@solo_admin
@formulario
def documentos_borrar(request):
    return _borrar_varios(
        request,
        TipoDocumento,
        "documentos",
        "documento_borrar",
        "borrar tipo de documento",
        "los usa algún tipo de expediente o alguna corrección",
    )


# --- Excel


def _descarga_excel(request, generar, nombre, volver):
    try:
        contenido = generar()
    except excel.ErrorExportacion as e:
        messages.error(request, f"No se puede exportar: {e}")
        return redirect(volver)
    respuesta = HttpResponse(contenido, content_type=excel.TIPO_XLSX)
    respuesta["Content-Disposition"] = f'attachment; filename="{nombre}.xlsx"'
    return respuesta


@solo_admin
@require_safe
def excel_exportar(request):
    tablas = request.GET.get("tablas")
    if tablas not in excel.TABLAS:
        tablas = "todo"
    return _descarga_excel(
        request,
        lambda: excel.exportar(tablas),
        f"configuracion-{tablas}-{timezone.localdate().isoformat()}",
        "documentos" if tablas == "documentos" else "expedientes",
    )


@solo_admin
@require_safe
def excel_plantilla(request):
    return _descarga_excel(
        request, lambda: excel.exportar(None), "plantilla-configuracion", "expedientes"
    )


@solo_admin
@formulario
def excel_importar(request):
    # Enlazado siempre con POST: un envío sin fichero llega con request.POST vacío.
    enviado = request.method == "POST"
    form = ImportarForm(request.POST, request.FILES) if enviado else ImportarForm()
    errores = []
    if enviado:
        if getattr(request, "ficheros_grandes", None):
            form.add_error(
                None,
                f"El fichero supera el máximo de {LimitesSubida.actual().max_zip_mb} MB. "
                "Comprueba que es el libro de configuración.",
            )
        elif form.is_valid():
            try:
                # Importación y registro juntos: no hay cambios sin rastro.
                with transaction.atomic():
                    resumen = excel.importar(
                        form.cleaned_data["fichero"], form.cleaned_data["confirmar"]
                    )
                    registrar(
                        "importar configuración",
                        request.user,
                        request,
                        objeto="excel_importar",
                        detalle=str(resumen)[:200],
                    )
            except excel.ErrorImportacion as e:
                errores = e.errores
            else:
                log.info("Configuración importada por el usuario %s: %s", request.user.pk, resumen)
                messages.success(request, f"Importado. {resumen}")
                return redirect("excel_importar")
    return render(
        request,
        "configuracion/importar.html",
        {
            "form": form,
            "errores": errores[: excel.MAX_ERRORES_VISIBLES],
            "num_errores": len(errores),
            "ocultos": max(0, len(errores) - excel.MAX_ERRORES_VISIBLES),
        },
    )


# --- LLM y límites


@solo_admin
@formulario
def config_llm(request):
    diagnostico = None
    form = ConfigLLMForm(request.POST or None, instance=ConfigLLM.actual())
    if request.method == "POST" and form.is_valid():
        if "diagnosticar" in request.POST:
            try:
                diagnostico = llm.diagnosticar(form.instance)
            except CANoValida as e:
                messages.error(request, str(e))
        elif "probar" in request.POST:
            try:
                messages.success(request, llm.probar(form.instance))
            except llm.LLMNoDisponible as e:
                messages.error(request, str(e))
        else:
            _registrar(request, "Guardado", form.save())
            messages.success(request, "Configuración guardada")
            return redirect("config_llm")
    return render(
        request,
        "configuracion/simple.html",
        {
            "form": form,
            "titulo": "Modelo de lenguaje (LLM)",
            "boton": "Guardar conexión",
            "probar": True,
            "diagnostico": diagnostico,
        },
    )


@solo_admin
@formulario
def config_afirma(request):
    diagnostico = None
    actual = ConfigAfirma.actual()
    form = ConfigAfirmaForm(request.POST or None, request.FILES or None, instance=actual)
    if request.method == "POST" and form.is_valid():
        if "diagnosticar" in request.POST:
            try:
                diagnostico = afirma.diagnosticar(form.instance)
            except CANoValida as e:
                messages.error(request, str(e))
        elif "probar" in request.POST:
            try:
                messages.success(request, afirma.probar(form.instance))
            except afirma.AfirmaNoDisponible as e:
                messages.error(request, str(e))
        else:
            _registrar(request, "Guardado", form.save())
            messages.success(request, "Configuración guardada")
            return redirect("config_afirma")
    return render(
        request,
        "configuracion/simple.html",
        {
            "form": form,
            "titulo": "Validación de firmas (@firma)",
            "boton": "Guardar conexión",
            "probar": True,
            "diagnostico": diagnostico,
        },
    )


@solo_admin
@formulario
def limites(request):
    form = LimitesForm(request.POST or None, instance=LimitesSubida.actual())
    if request.method == "POST" and form.is_valid():
        _registrar(request, "Guardado", form.save())
        messages.success(request, "Límites guardados")
        return redirect("limites")
    return render(
        request,
        "configuracion/simple.html",
        {"form": form, "titulo": "Límites de subida", "boton": "Guardar límites"},
    )
