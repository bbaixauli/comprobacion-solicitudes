"""Qué documentación falta y qué datos hay, combinando lo extraído y lo corregido."""

from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from config import formato

from .models import CorreccionValor, Documento, Fichero, Solicitud
from .validadores import VALIDADORES, ValorInvalido
from .valoracion import AUTOMATICOS, RESPUESTA, RESUMEN


@dataclass
class Dato:
    """Campo tal como lo ve el gestor."""

    clave: str
    etiqueta: str
    tipo: str
    extraido: object = None  # ValorExtraido
    correccion: object = None  # CorreccionValor

    @property
    def valor(self):
        if self.correccion:
            return self.correccion.valor
        return self.extraido.valor if self.extraido else ""

    @property
    def mostrar(self):
        """El valor con el formato que lee una persona: 19/11/2026, 1.250,00 €."""
        return formato.dato(self.valor, self.tipo)

    @property
    def problema(self):
        if self.correccion:
            return self.correccion.problema
        return self.extraido.problema if self.extraido else ""

    @property
    def automatico(self):
        """Texto redactado por el LLM, no copiado del documento."""
        return self.tipo in AUTOMATICOS and self.correccion is None

    @property
    def largo(self):
        return self.tipo in AUTOMATICOS


def datos(documento):
    """Campos del documento: los extraídos, los configurados y los corregidos."""
    tipo = documento.tipo_efectivo
    resultado = {
        v.clave: Dato(v.clave, v.etiqueta, v.tipo, extraido=v) for v in documento.valores.all()
    }
    if tipo:
        for c in tipo.campos.all():
            resultado.setdefault(c.clave, Dato(c.clave, c.etiqueta, c.tipo))
        if tipo.generar_resumen:
            resultado.setdefault(RESUMEN, Dato(RESUMEN, "Resumen", "resumen"))
        if tipo.pregunta:
            resultado.setdefault(RESPUESTA, Dato(RESPUESTA, tipo.pregunta, "respuesta"))
        for c in documento.correcciones.all():
            if c.tipo_documento_id == tipo.pk:
                dato = resultado.setdefault(c.clave, Dato(c.clave, c.etiqueta, c.tipo))
                # La respuesta corregida de una pregunta no vale para otra distinta.
                if c.clave != RESPUESTA or c.etiqueta == dato.etiqueta:
                    dato.correccion = c
    return list(resultado.values())


@dataclass
class Esperado:
    esperado: object  # DocumentoEsperado
    documentos: list = field(default_factory=list)

    @property
    def falta(self):
        return self.esperado.obligatorio and not self.documentos


@dataclass
class Revision:
    esperados: list
    otros: list  # no reconocidos o de un tipo no esperado
    sin_clasificar: list  # en curso o con error
    ficheros_sin_leer: list
    reemplazados: list
    envios: list

    @property
    def faltan(self):
        return [e for e in self.esperados if e.falta]

    @property
    def provisional(self):
        """Lo que falta podría estar en algo que aún no se ha podido analizar."""
        return bool(self.sin_clasificar or self.ficheros_sin_leer)


def revisar(envio):
    """Compara con lo esperado los documentos que cuentan al recibir ese envío.

    Lo decide el código, no el LLM.
    """
    envios = envio.solicitud.vigentes(hasta=envio.version)
    documentos = list(
        Documento.objects.filter(fichero__envio__in=envios)
        .select_related("fichero__envio", "tipo", "tipo_manual", "corregido_por")
        .prefetch_related("valores", "correcciones", "tipo__campos", "tipo_manual__campos")
        .order_by("fichero__ruta_original", "fichero__envio__version", "pagina_inicio")
    )
    esperados = {
        e.tipo_documento_id: Esperado(e)
        for e in envio.solicitud.tipo.esperados.select_related("tipo_documento")
    }
    otros, sin_clasificar, reemplazados = [], [], []
    presentes = {d.pk for d in documentos}
    for d in documentos:
        d.datos = datos(d)
        tipo = d.tipo_efectivo
        if d.reemplazado_por_id in presentes:
            reemplazados.append(d)
        elif not d.clasificado:
            sin_clasificar.append(d)
        elif tipo and tipo.pk in esperados:
            esperados[tipo.pk].documentos.append(d)
        else:
            otros.append(d)
    E = Fichero.Estado
    sin_leer = list(
        Fichero.objects.filter(
            envio__in=envios, estado__in=[E.PENDIENTE, E.PROCESANDO, E.NO_PROCESADO, E.ERROR]
        ).order_by("ruta_original", "envio__version")
    )
    return Revision(list(esperados.values()), otros, sin_clasificar, sin_leer, reemplazados, envios)


def fijar_tipo(documento, tipo, usuario):
    """Corrige (o confirma) el tipo. `tipo` nulo significa que no es ninguno de los esperados."""
    Documento.objects.filter(pk=documento.pk).update(
        tipo_corregido=True,
        tipo_manual=tipo,
        tipo_manual_nombre=tipo.nombre if tipo else "",
        corregido_por=usuario,
        corregido=timezone.now(),
    )


def quitar_tipo(documento):
    Documento.objects.filter(pk=documento.pk).update(
        tipo_corregido=False,
        tipo_manual=None,
        tipo_manual_nombre="",
        corregido_por=None,
        corregido=None,
    )


def candidatos(documento):
    """Documentos que pueden ocupar el lugar de este."""
    solicitud = documento.fichero.envio.solicitud
    return (
        Documento.objects.filter(
            fichero__envio__in=solicitud.vigentes(), reemplazado_por__isnull=True
        )
        .exclude(pk=documento.pk)
        .select_related("fichero__envio")
        .order_by("fichero__ruta_original")
    )


@transaction.atomic
def reemplazar(documento, otro, usuario):
    """Marca que `otro` ocupa su lugar. Devuelve si se ha podido."""
    # El bloqueo impide que dos personas formen un ciclo a la vez.
    Solicitud.objects.select_for_update().get(pk=documento.fichero.envio.solicitud_id)
    if otro is None or not candidatos(documento).filter(pk=otro.pk).exists():
        return False
    Documento.objects.filter(pk=documento.pk).update(
        reemplazado_por=otro, reemplazado_usuario=usuario, reemplazado=timezone.now()
    )
    return True


def deshacer_reemplazo(documento):
    Documento.objects.filter(pk=documento.pk).update(
        reemplazado_por=None, reemplazado_usuario=None, reemplazado=None
    )


@transaction.atomic
def corregir_campos(documento, enviados, usuario):
    """Guarda {clave: (valor mostrado, valor enviado, deshacer)}. Devuelve cuántos cambian.

    Solo cambia lo que el gestor ha modificado respecto a lo que veía: así no se pisa lo que
    otra persona haya corregido entretanto.
    """
    tipo, cambios = documento.tipo_efectivo, 0
    for dato in datos(documento):
        if dato.clave not in enviados:
            continue
        mostrado, enviado, deshacer = enviados[dato.clave]
        if deshacer:
            if dato.correccion:
                dato.correccion.delete()
                cambios += 1
            continue
        if enviado == mostrado:
            continue
        valor, problema = enviado, ""
        if enviado:
            try:
                valor = VALIDADORES[dato.tipo](enviado)
            except ValorInvalido as e:
                # Se admite: el documento puede tener realmente un dato incorrecto.
                problema = str(e)
        CorreccionValor.objects.update_or_create(
            documento=documento,
            tipo_documento=tipo,
            clave=dato.clave,
            defaults={
                "etiqueta": dato.etiqueta,
                "tipo": dato.tipo,
                "valor": valor,
                "problema": problema,
                "usuario": usuario,
            },
        )
        cambios += 1
    if cambios and not documento.tipo_corregido:
        # Corregir un campo confirma el tipo: un reproceso no debe ocultar la corrección.
        fijar_tipo(documento, tipo, usuario)
    return cambios
