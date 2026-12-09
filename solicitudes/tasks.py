import logging
import tempfile
import uuid
from functools import partial

import procrastinate
from django.db import transaction
from django.utils import timezone
from procrastinate.contrib.django import app

from configuracion import afirma, llm
from configuracion.models import ConfigAfirma, ConfigLLM, LimitesSubida

from . import analisis, ingesta, ocr, separacion
from .models import Documento, Envio, Fichero, Informe, LlamadaLLM, Pagina, ValorExtraido
from .vision import Vision

log = logging.getLogger(__name__)
PRIORIDAD_API = -10


def encolar(tarea, envio, **argumentos):
    """Lo que llega por la API espera a que se atienda lo que suben las personas."""
    if envio.token_id:
        tarea = tarea.configure(priority=PRIORIDAD_API)
    tarea.defer(**argumentos)


@app.task(queue="diagnostico")
def diagnostico(texto):
    """Comprueba de extremo a extremo que la cola y el worker funcionan."""
    log.info("Tarea de diagnóstico ejecutada: %s", texto)
    return texto


@app.task(queue="ingesta")
def extraer_envio(envio_id):
    envio = Envio.objects.select_related("solicitud").get(pk=envio_id)
    try:
        if envio.estado == Envio.Estado.PENDIENTE:
            ingesta.extraer(envio)
        # Después de confirmar: en el worker la cola usa otra conexión y, dentro de la
        # transacción, la tarea podría empezar antes de que el fichero exista. Si se repite
        # la extracción, se vuelven a encolar los pendientes; procesar dos veces es inocuo.
        for fichero in envio.ficheros.filter(estado=Fichero.Estado.PENDIENTE):
            encolar(procesar_fichero, envio, fichero_id=fichero.pk)
    except ingesta.ErrorIngesta as e:
        _error(envio, str(e))
    except Exception:
        log.exception("Error al extraer el envío %s", envio_id)
        _error(envio, "Error interno al extraer el ZIP")
    envio.solicitud.recalcular_estado()


@app.task(queue="ingesta")
def procesar_fichero(fichero_id):
    # La actualización condicional impide que dos tareas procesen el mismo fichero.
    E = Fichero.Estado
    if not Fichero.objects.filter(pk=fichero_id, estado=E.PENDIENTE).update(
        estado=E.PROCESANDO, error=""
    ):
        return
    fichero = Fichero.objects.select_related("envio__solicitud").get(pk=fichero_id)
    try:
        _leer(fichero)
        fichero.estado = E.PROCESADO
    except ocr.ErrorLectura as e:
        fichero.estado, fichero.error = E.ERROR, str(e)
    except Exception:
        log.exception("Error al procesar el fichero %s", fichero_id)
        fichero.estado, fichero.error = E.ERROR, "Error interno al procesar el fichero"
    fichero.save(update_fields=["estado", "error", "num_paginas", "firmas", "firmas_error"])
    if fichero.firmas and ConfigAfirma.activa():
        encolar_validacion(fichero)
    # También si ha fallado alguna página: se analiza lo que se ha podido leer.
    for documento in fichero.documentos.filter(estado=Documento.Estado.PENDIENTE):
        encolar(analizar_documento, fichero.envio, documento_id=documento.pk)
    fichero.envio.solicitud.recalcular_estado()


def _leer(fichero):
    with fichero.archivo.open() as archivo:
        if ingesta.huella(archivo) != fichero.sha256:
            raise ocr.ErrorLectura("El fichero guardado no coincide con el original")
    ruta = fichero.archivo.path
    fichero.num_paginas = ocr.numero_paginas(ruta)
    comprobar_firmas(fichero)
    maximo = LimitesSubida.actual().max_paginas
    if fichero.num_paginas > maximo:
        raise ocr.ErrorLectura(f"El fichero tiene más de {maximo} páginas")
    fichero.paginas.all().delete()
    fallidas = []
    with tempfile.TemporaryDirectory() as carpeta:
        for numero in range(1, fichero.num_paginas + 1):
            pagina = Pagina(fichero=fichero, numero=numero)
            try:
                nativo, reconocido = ocr.leer_pagina(ruta, numero, carpeta)
            except ocr.ErrorLectura as e:
                pagina.origen, pagina.error = Pagina.Origen.ERROR, str(e)
                fallidas.append(str(numero))
            else:
                pagina.texto_nativo, pagina.texto_ocr = nativo, reconocido or ""
                if reconocido is None:
                    pagina.origen = Pagina.Origen.NATIVO
                else:
                    pagina.origen = Pagina.Origen.MIXTO if nativo else Pagina.Origen.OCR
            pagina.save()
    if not fichero.documentos.exists():
        Documento.objects.create(fichero=fichero)
    for documento in fichero.documentos.all():
        preparar_analisis(documento)
    if fallidas:
        raise ocr.ErrorLectura(f"No se han podido leer las páginas: {', '.join(fallidas)}")


def comprobar_firmas(fichero):
    """Firmas electrónicas del PDF. Si no se pueden comprobar, el fichero se procesa igual."""
    if fichero.formato != "pdf":
        fichero.firmas, fichero.firmas_error = None, ""
        return
    try:
        fichero.firmas, fichero.firmas_error = ocr.firmas(fichero.archivo.path), ""
    except ocr.ErrorLectura as e:
        fichero.firmas, fichero.firmas_error = None, str(e)


# --- Validación con @firma (#54)


class ReintentarAfirma(Exception):
    """@firma no ha respondido: se reintenta más tarde."""


def _resultado_afirma(estado, mensaje):
    ahora = timezone.now().isoformat()
    return {"estado": estado, "mensaje": mensaje[:500], "detalle": "", "fecha": ahora}


def encolar_validacion(fichero):
    """Marca las firmas como pendientes de @firma y encola su validación."""
    firmas = [
        f if f.get("error") else f | {"afirma": _resultado_afirma("pendiente", "En cola")}
        for f in fichero.firmas or []
    ]
    Fichero.objects.filter(pk=fichero.pk).update(firmas=firmas)
    fichero.firmas = firmas
    encolar(validar_firmas_afirma, fichero.envio, fichero_id=fichero.pk)


def validar_firmas(fichero, config):
    """Valida con @firma cada firma del PDF. Devuelve si alguna debe reintentarse."""
    firmas = [dict(f) for f in fichero.firmas or []]
    if not firmas:
        return False
    try:
        extraidas = ocr.firmas_para_validar(fichero.archivo.path)
    except ocr.ErrorLectura as e:
        extraidas = [{"error": str(e)}] * len(firmas)
    reintentar = False
    for firma, datos in zip(firmas, extraidas, strict=False):
        if firma.get("error"):
            continue
        if datos.get("error") or datos.get("campo") != firma.get("campo"):
            mensaje = datos.get("error") or "La firma no coincide con la comprobada"
            firma["afirma"] = _resultado_afirma("error", f"No se puede enviar a @firma: {mensaje}")
            continue
        try:
            firma["afirma"] = afirma.validar(
                config, datos["cms"], datos["algoritmo"], datos["huella"]
            ).como_dato()
        except afirma.AfirmaNoDisponible as e:
            estado = "pendiente" if e.transitorio else "error"
            firma["afirma"] = _resultado_afirma(estado, str(e))
            reintentar |= e.transitorio
    # Solo las firmas: el resto del fichero lo puede estar cambiando otra tarea.
    Fichero.objects.filter(pk=fichero.pk).update(firmas=firmas)
    fichero.firmas = firmas
    return reintentar


@app.task(
    queue="llm",
    retry=procrastinate.RetryStrategy(
        max_attempts=5, exponential_wait=60, retry_exceptions={ReintentarAfirma}
    ),
)
def validar_firmas_afirma(fichero_id):
    config = ConfigAfirma.activa()
    fichero = Fichero.objects.filter(pk=fichero_id).first()
    if config is None or fichero is None or not fichero.firmas:
        return
    if validar_firmas(fichero, config):
        raise ReintentarAfirma(fichero_id)


def preparar_analisis(documento):
    """Descarta el análisis anterior, incluso si está en curso. Conserva las correcciones."""
    with transaction.atomic():
        consulta = Documento.objects.filter(pk=documento.pk)
        consulta.update(
            estado=Documento.Estado.PENDIENTE,
            analisis=None,
            error="",
            recuperaciones=0,
            imagenes=0,
            aviso="",
        )
        # Con el tipo corregido no se vuelve a clasificar: se conserva lo que se detectó.
        consulta.filter(tipo_corregido=False).update(
            tipo=None,
            tipo_nombre="",
            confianza="",
            motivo="",
            varios_documentos=False,
        )
        documento.valores.all().delete()


@app.task(queue="llm")
def analizar_documento(documento_id):
    E = Documento.Estado
    token = uuid.uuid4()
    if not Documento.objects.filter(pk=documento_id, estado=E.PENDIENTE).update(
        estado=E.ANALIZANDO, analisis=token
    ):
        return
    documento = Documento.objects.select_related("fichero__envio__solicitud__tipo").get(
        pk=documento_id
    )
    solicitud = documento.fichero.envio.solicitud
    cambios, valores, inicios = {}, [], []

    def registrar(llamada):
        LlamadaLLM.objects.create(documento_id=documento_id, **vars(llamada))

    try:
        config = ConfigLLM.actual()
        if config is None:
            raise llm.LLMNoDisponible("El LLM no está configurado")
        paginas = [(p.numero, p.texto) for p in documento.paginas()]
        vision = _vision(documento, config)
        cambios = {"estado": E.ANALIZADO, "modelo": config.modelo, "analizado": timezone.now()}
        if documento.tipo_corregido:
            extraidos = _extraer_corregido(documento, paginas, config, registrar, vision)
        else:
            esperados = solicitud.tipo.esperados.select_related("tipo_documento")
            separar = None
            if separacion.se_puede_detectar(documento):
                separar = partial(separacion.detectar, paginas, config, registrar, vision)
            r = analisis.analizar(paginas, esperados, config, registrar, vision, separar)
            extraidos, inicios = r.valores, r.inicios
            cambios |= {
                "tipo": r.tipo,
                "tipo_nombre": r.tipo.nombre if r.tipo else "",
                "confianza": r.confianza,
                "motivo": r.motivo,
                "varios_documentos": r.varios_documentos,
                "aviso": r.aviso,
            }
        valores = [ValorExtraido(documento=documento, **vars(v)) for v in extraidos]
        if vision:
            avisos = [a for a in (cambios.get("aviso"), vision.aviso) if a]
            cambios |= {"imagenes": len(vision.enviadas), "aviso": ". ".join(avisos)}
    except llm.LLMNoDisponible as e:
        cambios = {"estado": E.ERROR, "error": str(e)}
    except Exception:
        log.exception("Error al analizar el documento %s", documento_id)
        cambios = {"estado": E.ERROR, "error": "Error interno al analizar el documento"}
    try:
        if inicios:
            _separar(documento, token, inicios)
        else:
            _guardar(documento_id, token, cambios, valores)
    except Exception:
        # Por ejemplo, si se ha borrado el tipo de documento entretanto.
        log.exception("Error al guardar el análisis del documento %s", documento_id)
        cambios = {"estado": E.ERROR, "error": "Error interno al guardar el análisis"}
        _guardar(documento_id, token, cambios, [])
    solicitud.recalcular_estado()


@app.task(queue="llm")
def generar_informe(informe_id):
    E = Informe.Estado
    if not Informe.objects.filter(pk=informe_id, estado=E.PENDIENTE).update(
        estado=E.GENERANDO, error=""
    ):
        return
    informe = Informe.objects.get(pk=informe_id)

    def registrar(llamada):
        LlamadaLLM.objects.create(informe_id=informe_id, **vars(llamada))

    def validar(texto):
        texto = texto.replace("\0", "").strip()
        if not texto:
            raise llm.RespuestaInvalida("El modelo ha devuelto un informe vacío")
        return texto

    try:
        config = ConfigLLM.actual()
        if config is None:
            raise llm.LLMNoDisponible("El LLM no está configurado")
        if len(informe.mensaje) > config.max_caracteres:
            raise llm.LLMNoDisponible("La información supera el tamaño máximo por llamada")
        mensajes = [
            {"role": "system", "content": informe.sistema},
            {"role": "user", "content": informe.mensaje},
        ]
        texto = llm.completar(config, "informe", mensajes, None, validar, registrar)
        cambios = {
            "estado": E.LISTO,
            "modelo": config.modelo,
            "texto_generado": texto,
            "texto": texto,
        }
    except llm.LLMNoDisponible as e:
        cambios = {"estado": E.ERROR, "error": str(e)}
    except Exception:
        log.exception("Error al generar el informe %s", informe_id)
        cambios = {"estado": E.ERROR, "error": "Error interno al generar el informe"}
    Informe.objects.filter(pk=informe_id, estado=E.GENERANDO).update(**cambios)


def _vision(documento, config):
    """Páginas que se enviarán como imagen, según la configuración. None si no se usa."""
    V = ConfigLLM.Vision
    if config.vision == V.NUNCA:
        return None
    paginas = documento.paginas()
    if config.vision == V.OCR:
        # Las que no se pudieron leer también: quizá el modelo pueda.
        paginas = paginas.exclude(origen=Pagina.Origen.NATIVO)
    ruta = documento.fichero.archivo.path
    return Vision(
        paginas.values_list("numero", flat=True),
        lambda numero: ocr.imagen_llm(ruta, numero, config.lado_imagen),
        config,
    )


def _separar(documento, token, inicios):
    """Divide el fichero, salvo que entretanto se haya pedido otro análisis."""
    with transaction.atomic():
        Fichero.objects.select_for_update().get(pk=documento.fichero_id)
        if not Documento.objects.filter(pk=documento.pk, analisis=token).exists():
            return
        nuevos = separacion.aplicar(documento.fichero, inicios, manual=False)
    # Después de confirmar: ver extraer_envio.
    for d in nuevos:
        encolar(analizar_documento, documento.fichero.envio, documento_id=d.pk)


def _extraer_corregido(documento, paginas, config, registrar, vision):
    if documento.tipo_manual:
        return analisis.extraer_tipo(paginas, documento.tipo_manual, config, registrar, vision)
    return []


def _guardar(documento_id, token, cambios, valores):
    with transaction.atomic():
        # Si entretanto se ha pedido otro análisis, este resultado se descarta.
        if Documento.objects.filter(pk=documento_id, analisis=token).update(**cambios):
            ValorExtraido.objects.filter(documento_id=documento_id).delete()
            ValorExtraido.objects.bulk_create(valores)


def _error(envio, mensaje):
    envio.estado, envio.error = Envio.Estado.ERROR, mensaje
    envio.save(update_fields=["estado", "error"])
