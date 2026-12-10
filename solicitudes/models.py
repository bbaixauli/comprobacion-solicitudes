import uuid

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.db.models import F, Q
from django.db.models.functions import Substr

from .formatos import BYTES, detectar

# AAAA-TTTTTT-NNNNNN: año, código del tipo (letras, cifras o _; distingue mayúsculas) y número.
PATRON_NUMERO = r"^[0-9]{4}-[A-Za-z0-9_]{6}-[0-9]{6}$"
PATRON_SHA256 = r"^[0-9a-f]{64}$"


def ruta_envio(instancia, nombre):
    # El nombre original no se usa en disco: procede del usuario.
    return f"envios/{uuid.uuid4().hex}.zip"


def ruta_fichero(instancia, nombre):
    return f"ficheros/{uuid.uuid4().hex}"


class SolicitudQuerySet(models.QuerySet):
    def visibles_para(self, usuario):
        """Punto único de control de acceso; por ahora todo gestor ve todo."""
        if usuario.is_authenticated and usuario.es_gestor:
            return self.all()
        return self.none()


class Recuperable(models.Model):
    """Se procesa en segundo plano y puede quedar a medias. Ver operacion/recuperacion.py."""

    huerfano_desde = models.DateTimeField(null=True, editable=False)
    recuperaciones = models.PositiveSmallIntegerField(default=0, editable=False)

    class Meta:
        abstract = True


class Solicitud(models.Model):
    class Estado(models.TextChoices):
        RECIBIDA = "recibida", "Recibida"
        PROCESANDO = "procesando", "Procesando"
        REVISABLE = "revisable", "Revisable"
        ERROR = "error", "Error"

    numero = models.CharField(
        "número de expediente",
        max_length=18,
        unique=True,
        validators=[RegexValidator(r"\A[0-9]{4}-[A-Za-z0-9_]{6}-[0-9]{6}\Z")],
    )
    anyo = models.GeneratedField(
        expression=Substr("numero", 1, 4),
        output_field=models.CharField(max_length=4),
        db_persist=True,
    )
    # Guarda el propio código, de modo que la base de datos puede comprobar que coincide
    # con el del número de expediente.
    tipo = models.ForeignKey(
        "configuracion.TipoExpediente",
        models.PROTECT,
        to_field="codigo",
        related_name="solicitudes",
    )
    secuencial = models.GeneratedField(
        expression=Substr("numero", 13, 6),
        output_field=models.CharField(max_length=6),
        db_persist=True,
    )
    estado = models.CharField(max_length=12, choices=Estado, default=Estado.RECIBIDA)
    creada = models.DateTimeField(auto_now_add=True)
    retenida = models.BooleanField(
        default=False, help_text="No se borra aunque venza su plazo de conservación."
    )

    objects = SolicitudQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "solicitudes"
        ordering = ["-creada", "-pk"]
        indexes = [models.Index(fields=["tipo", "anyo"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(numero__regex=PATRON_NUMERO), name="solicitud_numero_valido"
            ),
            models.CheckConstraint(
                condition=Q(tipo=Substr("numero", 6, 6)), name="solicitud_tipo_coincide"
            ),
        ]

    def __str__(self):
        return self.numero

    def save(self, *args, **kwargs):
        if not self.tipo_id:
            self.tipo_id = self.numero[5:11]
        super().save(*args, **kwargs)

    @property
    def envio_actual(self):
        return self.envios.first()

    def vigentes(self, hasta=None):
        """Envíos que cuentan: desde la última sustitución, sin los fallidos.

        Con `hasta`, los que contaban al recibir esa versión.
        """
        envios = [
            e
            for e in self.envios.order_by("version")
            if e.estado != Envio.Estado.ERROR and (hasta is None or e.version <= hasta)
        ]
        inicio = max((n for n, e in enumerate(envios) if e.sustituye), default=0)
        return envios[inicio:]

    def recalcular_estado(self):
        """Estado según los envíos vigentes; los sustituidos y los fallidos no influyen."""
        with transaction.atomic():
            solicitud = Solicitud.objects.select_for_update().get(pk=self.pk)
            vigentes = solicitud.vigentes()
            if not vigentes and solicitud.envio_actual is None:
                return
            F, D = Fichero.Estado, Documento.Estado
            en_curso = (
                any(e.estado == Envio.Estado.PENDIENTE for e in vigentes)
                or Fichero.objects.filter(
                    envio__in=vigentes, estado__in=[F.PENDIENTE, F.PROCESANDO]
                ).exists()
                or Documento.objects.filter(
                    fichero__envio__in=vigentes, estado__in=[D.PENDIENTE, D.ANALIZANDO]
                ).exists()
            )
            if not vigentes:
                solicitud.estado = self.Estado.ERROR
            elif en_curso:
                solicitud.estado = self.Estado.PROCESANDO
            else:
                # Los ficheros con error se muestran, pero no impiden revisar el resto.
                solicitud.estado = self.Estado.REVISABLE
            solicitud.save(update_fields=["estado"])
        self.estado = solicitud.estado


class Envio(Recuperable):
    """Cada aportación recibida, como ZIP. Añade a las anteriores o las sustituye."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        EXTRAIDO = "extraido", "Extraído"
        ERROR = "error", "Error"

    solicitud = models.ForeignKey(Solicitud, models.CASCADE, related_name="envios")
    version = models.PositiveIntegerField()
    sustituye = models.BooleanField("sustituye a las anteriores", default=False)
    nombre_original = models.CharField(max_length=255)
    archivo = models.FileField(upload_to=ruta_envio)
    sha256 = models.CharField(max_length=64)
    # De una persona o de un token de la API: exactamente uno.
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.PROTECT, null=True, blank=True, related_name="envios"
    )
    token = models.ForeignKey(
        "api.TokenAPI", models.PROTECT, null=True, blank=True, related_name="envios"
    )
    recibido = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(max_length=10, choices=Estado, default=Estado.PENDIENTE)
    error = models.TextField(blank=True)

    class Meta:
        verbose_name = "envío"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["solicitud", "version"], name="envio_version_unica"),
            models.CheckConstraint(condition=Q(version__gte=1), name="envio_version_positiva"),
            models.CheckConstraint(
                condition=Q(usuario__isnull=False, token__isnull=True)
                | Q(usuario__isnull=True, token__isnull=False),
                name="envio_un_origen",
            ),
            models.CheckConstraint(
                condition=Q(sha256__regex=PATRON_SHA256), name="envio_sha256_valido"
            ),
        ]

    def __str__(self):
        return f"{self.solicitud} v{self.version}"

    @property
    def origen(self):
        return self.token or self.usuario


class Fichero(Recuperable):
    """Fichero contenido en un ZIP; el original nunca se modifica."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        PROCESANDO = "procesando", "Procesando"
        PROCESADO = "procesado", "Procesado"
        NO_PROCESADO = "no_procesado", "No procesado"
        # Asignado a un tipo de documento por su extensión, sin leer su contenido.
        SIN_ANALIZAR = "sin_analizar", "Recibido sin analizar"
        DUPLICADO = "duplicado", "Ya aportado"
        ERROR = "error", "Error"

    envio = models.ForeignKey(Envio, models.CASCADE, related_name="ficheros")
    ruta_original = models.CharField("ruta dentro del ZIP", max_length=1024)
    # Vacíos si el fichero estaba dañado dentro del ZIP.
    archivo = models.FileField(upload_to=ruta_fichero, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    # Vacío si no se admite. Ver formatos.py.
    formato = models.CharField(max_length=5, blank=True)
    # Un gestor ha decidido cómo se separa (o que no se separa): no se detecta de nuevo.
    separacion_manual = models.BooleanField(default=False)
    duplicado_de = models.ForeignKey(
        "self", models.SET_NULL, null=True, blank=True, related_name="duplicados"
    )
    num_paginas = models.PositiveIntegerField("páginas", null=True, blank=True)
    estado = models.CharField(max_length=12, choices=Estado, default=Estado.PENDIENTE)
    error = models.TextField(blank=True)
    # Firmas electrónicas del PDF (ver firmas.py). None: sin comprobar; [] : no tiene.
    firmas = models.JSONField(null=True, blank=True, editable=False)
    firmas_error = models.TextField(blank=True, editable=False)

    class Meta:
        ordering = ["ruta_original"]
        constraints = [
            models.UniqueConstraint(fields=["envio", "ruta_original"], name="fichero_ruta_unica"),
            models.CheckConstraint(
                condition=Q(sha256__regex=PATRON_SHA256) | Q(sha256="", archivo=""),
                name="fichero_sha256_valido",
            ),
        ]

    def __str__(self):
        return self.ruta_original

    @property
    def se_puede_reintentar(self):
        """Lo que falló, y lo que se recibió antes de admitir su formato."""
        if not self.archivo:
            return False
        if self.estado == self.Estado.NO_PROCESADO:
            return bool(self.detectar_formato())
        return self.estado == self.Estado.ERROR

    def detectar_formato(self):
        try:
            with self.archivo.open() as f:
                return detectar(f.read(BYTES))
        except OSError:
            return ""


class Pagina(models.Model):
    class Origen(models.TextChoices):
        NATIVO = "nativo", "Texto del PDF"
        OCR = "ocr", "Reconocimiento de texto (OCR)"
        MIXTO = "mixto", "Texto del PDF y reconocimiento de texto (OCR)"
        ERROR = "error", "Error"

    fichero = models.ForeignKey(Fichero, models.CASCADE, related_name="paginas")
    numero = models.PositiveIntegerField("número")
    origen = models.CharField(max_length=10, choices=Origen)
    texto_nativo = models.TextField(blank=True)
    texto_ocr = models.TextField("texto de OCR", blank=True)
    error = models.TextField(blank=True)

    class Meta:
        verbose_name = "página"
        ordering = ["numero"]
        constraints = [
            models.UniqueConstraint(fields=["fichero", "numero"], name="pagina_unica"),
            models.CheckConstraint(condition=Q(numero__gte=1), name="pagina_numero_positivo"),
        ]

    def __str__(self):
        return f"{self.fichero} p. {self.numero}"

    @property
    def texto(self):
        return "\n\n".join(t for t in (self.texto_nativo, self.texto_ocr) if t)


class Documento(Recuperable):
    """Documento lógico: un rango de páginas, o el fichero entero si no hay rango."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de analizar"
        ANALIZANDO = "analizando", "Analizando"
        ANALIZADO = "analizado", "Analizado"
        ERROR = "error", "Error"

    class Confianza(models.TextChoices):
        ALTA = "alta", "Alta"
        MEDIA = "media", "Media"
        BAJA = "baja", "Baja"

    fichero = models.ForeignKey(Fichero, models.CASCADE, related_name="documentos")
    pagina_inicio = models.PositiveIntegerField("página inicial", null=True, blank=True)
    pagina_fin = models.PositiveIntegerField("página final", null=True, blank=True)

    estado = models.CharField(max_length=12, choices=Estado, default=Estado.PENDIENTE)
    error = models.TextField(blank=True)
    # Identifica el análisis en curso: uno anterior no puede pisar su resultado.
    analisis = models.UUIDField(null=True, editable=False)
    analizado = models.DateTimeField(null=True, blank=True)
    modelo = models.CharField(max_length=200, blank=True)
    # Nulo si es «otro». El nombre se copia para conservar el resultado si cambia el catálogo.
    tipo = models.ForeignKey(
        "configuracion.TipoDocumento",
        models.SET_NULL,
        null=True,
        blank=True,
        related_name="documentos",
    )
    tipo_nombre = models.CharField(max_length=200, blank=True)
    confianza = models.CharField(max_length=5, choices=Confianza, blank=True)
    motivo = models.TextField(blank=True)
    varios_documentos = models.BooleanField(default=False)
    # Páginas enviadas al modelo como imagen, y si no se ha podido.
    imagenes = models.PositiveIntegerField("imágenes enviadas", default=0)
    aviso = models.TextField(blank=True)

    # Corrección del gestor. No toca lo detectado y sobrevive a los reprocesos.
    tipo_corregido = models.BooleanField(default=False)
    tipo_manual = models.ForeignKey(
        "configuracion.TipoDocumento",
        models.PROTECT,
        null=True,
        blank=True,
        related_name="documentos_corregidos",
    )
    tipo_manual_nombre = models.CharField(max_length=200, blank=True)
    corregido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.PROTECT, null=True, blank=True, related_name="+"
    )
    corregido = models.DateTimeField(null=True, blank=True)
    # Otro documento de la solicitud que ocupa su lugar. No se borra y se puede deshacer.
    reemplazado_por = models.ForeignKey(
        "self", models.SET_NULL, null=True, blank=True, related_name="reemplaza_a"
    )
    reemplazado_usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.PROTECT, null=True, blank=True, related_name="+"
    )
    reemplazado = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["fichero", "pagina_inicio"]
        constraints = [
            models.CheckConstraint(
                condition=Q(pagina_inicio__isnull=True, pagina_fin__isnull=True)
                | Q(
                    pagina_inicio__isnull=False,
                    pagina_fin__isnull=False,
                    pagina_inicio__gte=1,
                    pagina_fin__gte=F("pagina_inicio"),
                ),
                name="documento_rango_valido",
            ),
            models.UniqueConstraint(
                fields=["fichero", "pagina_inicio"],
                name="documento_inicio_unico",
                nulls_distinct=False,
            ),
        ]

    def __str__(self):
        if self.pagina_inicio is None:
            return str(self.fichero)
        return f"{self.fichero} ({self.pagina_inicio}-{self.pagina_fin})"

    def paginas(self):
        paginas = self.fichero.paginas.all()
        if self.pagina_inicio is not None:
            paginas = paginas.filter(numero__range=(self.pagina_inicio, self.pagina_fin))
        return paginas

    @property
    def tipo_efectivo(self):
        return self.tipo_manual if self.tipo_corregido else self.tipo

    @property
    def nombre_efectivo(self):
        return self.tipo_manual_nombre if self.tipo_corregido else self.tipo_nombre

    @property
    def sin_analizar(self):
        """Se recibe sin analizar: no tiene páginas ni se envía al modelo de lenguaje."""
        return self.fichero.estado == Fichero.Estado.SIN_ANALIZAR

    @property
    def clasificado(self):
        return self.tipo_corregido or self.estado == self.Estado.ANALIZADO

    @property
    def en_curso(self):
        return self.estado in (self.Estado.PENDIENTE, self.Estado.ANALIZANDO)


class ValorExtraido(models.Model):
    """Campo de un documento. Etiqueta y tipo se copian de la configuración del momento."""

    documento = models.ForeignKey(Documento, models.CASCADE, related_name="valores")
    clave = models.CharField(max_length=50)
    etiqueta = models.CharField(max_length=500)
    tipo = models.CharField(max_length=10)
    orden = models.PositiveSmallIntegerField(default=0)
    literal = models.TextField("texto en el documento", blank=True)
    valor = models.TextField("valor normalizado", blank=True)
    pagina = models.PositiveIntegerField("página", null=True, blank=True)
    cita = models.TextField(blank=True)
    cita_verificada = models.BooleanField(default=False)
    valido = models.BooleanField(default=False)
    problema = models.TextField(blank=True)

    class Meta:
        verbose_name = "valor extraído"
        verbose_name_plural = "valores extraídos"
        ordering = ["orden", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["documento", "clave"], name="valor_clave_unica")
        ]

    def __str__(self):
        return f"{self.etiqueta}: {self.valor}"


class CorreccionValor(models.Model):
    """Valor fijado por un gestor. Aparte de lo extraído, que cambia en cada reproceso."""

    documento = models.ForeignKey(Documento, models.CASCADE, related_name="correcciones")
    # Cada tipo tiene sus campos: al cambiar el tipo no se mezclan.
    tipo_documento = models.ForeignKey(
        "configuracion.TipoDocumento", models.PROTECT, related_name="correcciones"
    )
    clave = models.CharField(max_length=50)
    etiqueta = models.CharField(max_length=500)
    tipo = models.CharField(max_length=10)
    valor = models.TextField(blank=True)
    problema = models.TextField(blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, related_name="+")
    fecha = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "corrección"
        verbose_name_plural = "correcciones"
        constraints = [
            models.UniqueConstraint(
                fields=["documento", "tipo_documento", "clave"], name="correccion_unica"
            )
        ]

    def __str__(self):
        return f"{self.etiqueta}: {self.valor}"


class Informe(Recuperable):
    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        GENERANDO = "generando", "Generando"
        LISTO = "listo", "Listo"
        ERROR = "error", "Error"

    solicitud = models.ForeignKey(Solicitud, models.CASCADE, related_name="informes")
    envio = models.ForeignKey(Envio, models.CASCADE, related_name="informes")
    version = models.PositiveIntegerField()
    estado = models.CharField(max_length=10, choices=Estado, default=Estado.PENDIENTE)
    error = models.TextField(blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, related_name="informes")
    creado = models.DateTimeField(auto_now_add=True)
    # En qué se basó: no cambia aunque cambien después el prompt, el modelo o los datos.
    prompt = models.TextField()
    sistema = models.TextField()
    mensaje = models.TextField()
    datos = models.JSONField()
    modelo = models.CharField(max_length=200, blank=True)
    texto_generado = models.TextField(blank=True)
    texto = models.TextField("texto", blank=True)
    # Cuenta las ediciones, para no pisar las de otra persona.
    edicion = models.PositiveIntegerField("edición", default=0)
    editado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.PROTECT, null=True, blank=True, related_name="+"
    )
    editado = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["solicitud", "version"], name="informe_version_unica")
        ]

    def __str__(self):
        return f"Informe {self.version} de {self.solicitud}"

    @property
    def en_curso(self):
        return self.estado in (self.Estado.PENDIENTE, self.Estado.GENERANDO)


class LlamadaLLM(models.Model):
    """Traza de uso. No contiene textos de documentos ni respuestas."""

    documento = models.ForeignKey(
        Documento, models.SET_NULL, null=True, blank=True, related_name="llamadas"
    )
    informe = models.ForeignKey(
        Informe, models.SET_NULL, null=True, blank=True, related_name="llamadas"
    )
    operacion = models.CharField("operación", max_length=20)
    modelo = models.CharField(max_length=200)
    intento = models.PositiveSmallIntegerField(default=1)
    tokens_entrada = models.PositiveIntegerField(null=True, blank=True)
    tokens_salida = models.PositiveIntegerField(null=True, blank=True)
    imagenes = models.PositiveSmallIntegerField("imágenes", default=0)
    duracion_ms = models.PositiveIntegerField("duración (ms)", default=0)
    error = models.TextField(blank=True)
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "llamada al LLM"
        verbose_name_plural = "llamadas al LLM"
        ordering = ["-creada", "-pk"]

    def __str__(self):
        return f"{self.operacion} ({self.modelo})"
