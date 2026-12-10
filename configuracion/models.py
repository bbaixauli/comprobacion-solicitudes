import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Lower

from config.diagnostico import proxy_del_entorno
from cuentas.secretos import ModeloConSecreto


class TipoExpediente(models.Model):
    codigo = models.CharField(
        "código",
        max_length=6,
        unique=True,
        validators=[
            RegexValidator(
                r"\A[A-Za-z0-9_]{6}\Z",
                "Escribe seis caracteres: letras sin acentos ni Ñ, cifras o _, por ejemplo URB_01.",
            )
        ],
        help_text="Los seis caracteres TTTTTT del número de expediente: letras sin acentos ni Ñ, "
        "cifras o _, por ejemplo URB_01. Distingue mayúsculas y minúsculas: URB_01 y urb_01 son "
        "tipos distintos. No se puede cambiar después.",
    )
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField("descripción", blank=True)
    prompt_informe = models.TextField("prompt del informe", blank=True)

    class Conservacion(models.TextChoices):
        DEFECTO = "defecto", "Plazo por defecto"
        DIAS = "dias", "Plazo propio"
        SIEMPRE = "siempre", "No borrar"

    conservacion = models.CharField(
        "conservación", max_length=10, choices=Conservacion, default=Conservacion.DEFECTO
    )
    conservacion_dias = models.PositiveIntegerField(
        "días de conservación",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(36500)],
        help_text="Solo con plazo propio. Desde la última aportación.",
    )
    activo = models.BooleanField(
        default=True, help_text="Solo se admiten solicitudes de tipos activos."
    )

    class Meta:
        verbose_name = "tipo de expediente"
        verbose_name_plural = "tipos de expediente"
        ordering = ["codigo"]
        constraints = [
            models.CheckConstraint(
                condition=Q(codigo__regex=r"^[A-Za-z0-9_]{6}$"),
                name="tipo_expediente_codigo_valido",
            )
        ]

    def __str__(self):
        return f"{self.codigo} — {self.nombre}"

    @transaction.atomic
    def clonar(self, codigo, nombre):
        """Copia el tipo y sus documentos esperados. El catálogo de documentos se comparte.

        La copia nace inactiva para poder revisarla antes de usarla.
        """
        copia = TipoExpediente.objects.create(
            codigo=codigo,
            nombre=nombre,
            descripcion=self.descripcion,
            prompt_informe=self.prompt_informe,
            conservacion=self.conservacion,
            conservacion_dias=self.conservacion_dias,
            activo=False,
        )
        for esperado in self.esperados.all():
            esperado.pk = None
            esperado._state.adding = True
            esperado.tipo_expediente = copia
            esperado.save()
        return copia


def no_reservado(valor):
    # «otro» es la respuesta del LLM cuando no reconoce el documento.
    if valor.strip().lower() == "otro":
        raise ValidationError("«Otro» está reservado. Elige otro nombre.")


# Las que la aplicación analiza, y los paquetes: no se pueden recibir sin analizar.
EXTENSIONES_ANALIZADAS = {
    "pdf", "jpg", "jpeg", "jpe", "png", "tif", "tiff", "webp", "heic", "heif", "zip",
}  # fmt: skip
_EXTENSION = re.compile(r"\A[a-z0-9]{1,10}\Z")


def lista_extensiones(valor):
    """«.ITE, bc3» → ["ite", "bc3"]: sin punto, en minúsculas y sin repetir."""
    return list(dict.fromkeys(e.lstrip(".").lower() for e in re.split(r"[\s,;]+", valor) if e))


def validar_extensiones(valor):
    for e in lista_extensiones(valor):
        if not _EXTENSION.match(e):
            raise ValidationError(f"«{e}» no es una extensión. Escribe, por ejemplo, ite.")
        if e in EXTENSIONES_ANALIZADAS:
            raise ValidationError(
                f"Los ficheros .{e} se analizan: no se pueden recibir sin analizar."
            )


class TipoDocumento(models.Model):
    nombre = models.CharField(max_length=200, validators=[no_reservado])
    descripcion = models.TextField(
        "descripción",
        blank=True,
        help_text="Ayuda al modelo de lenguaje (LLM) a reconocer el documento.",
    )
    generar_resumen = models.BooleanField(
        default=False, help_text="Genera un párrafo que resume el contenido."
    )
    pregunta = models.CharField(
        max_length=500,
        blank=True,
        help_text="El modelo de lenguaje la responde con citas, por ejemplo: ¿justifica la "
        "necesidad?",
    )
    extensiones = models.CharField(
        "extensiones sin analizar",
        max_length=200,
        blank=True,
        validators=[validar_extensiones],
        help_text="Los ficheros con estas extensiones se asignan a este tipo sin analizar su "
        "contenido, por ejemplo: ite. Separadas por espacios.",
    )

    class Meta:
        verbose_name = "tipo de documento"
        verbose_name_plural = "tipos de documento"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                Lower("nombre"),
                name="tipo_documento_nombre_unico",
                violation_error_message="Ya existe un tipo de documento con ese nombre.",
            )
        ]

    def __str__(self):
        return self.nombre

    def clean(self):
        super().clean()
        self.extensiones = " ".join(lista_extensiones(self.extensiones))
        otros = TipoDocumento.objects.exclude(pk=self.pk).exclude(extensiones="")
        for e in lista_extensiones(self.extensiones):
            if repetido := next((t for t in otros if e in lista_extensiones(t.extensiones)), None):
                raise ValidationError(
                    {"extensiones": f"La extensión {e} ya es de «{repetido}». Quítala de allí."}
                )

    @classmethod
    def por_extension(cls):
        """{extensión: tipo} de los ficheros que se reciben sin analizar."""
        tipos = cls.objects.exclude(extensiones="")
        return {e: t for t in tipos for e in lista_extensiones(t.extensiones)}


class CampoDocumento(models.Model):
    class Tipo(models.TextChoices):
        TEXTO = "texto", "Texto"
        FECHA = "fecha", "Fecha"
        IMPORTE = "importe", "Importe"
        NUMERO = "numero", "Número"
        SI_NO = "si_no", "Sí/No"
        NIF = "nif", "NIF/NIE/CIF"
        IBAN = "iban", "IBAN"

    tipo_documento = models.ForeignKey(TipoDocumento, models.CASCADE, related_name="campos")
    clave = models.CharField(
        max_length=50,
        validators=[
            RegexValidator(
                r"\A[a-z][a-z0-9_]*\Z",
                "Empieza por letra; solo minúsculas sin acentos, cifras y guion bajo.",
            )
        ],
    )
    etiqueta = models.CharField(max_length=100)
    tipo = models.CharField(max_length=10, choices=Tipo, default=Tipo.TEXTO)
    descripcion = models.CharField("descripción", max_length=500, blank=True)
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = "campo"
        ordering = ["orden", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["tipo_documento", "clave"], name="campo_clave_unica")
        ]

    def __str__(self):
        return self.etiqueta


class DocumentoEsperado(models.Model):
    tipo_expediente = models.ForeignKey(TipoExpediente, models.CASCADE, related_name="esperados")
    tipo_documento = models.ForeignKey(
        TipoDocumento, models.PROTECT, related_name="esperados", verbose_name="documento"
    )
    obligatorio = models.BooleanField(default=True)
    descripcion = models.CharField(
        "descripción específica",
        max_length=500,
        blank=True,
        help_text="Se añade a la del documento solo en este tipo de expediente.",
    )
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = "documento esperado"
        verbose_name_plural = "documentos esperados"
        ordering = ["orden", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["tipo_expediente", "tipo_documento"], name="documento_esperado_unico"
            )
        ]

    def __str__(self):
        return str(self.tipo_documento)


def validar_url(valor):
    # URLValidator no admite nombres internos sin dominio (http://litellm:4000).
    try:
        partes = urlsplit(valor)
        valida = (
            partes.scheme in ("http", "https")
            and partes.hostname
            and partes.port != 0
            and not (partes.username or partes.password or partes.query or partes.fragment)
            and not any(c.isspace() for c in valor)
        )
    except ValueError:
        valida = False
    if not valida:
        raise ValidationError("Indica una URL http(s) sin usuario, parámetros ni espacios.")


def validar_proxy(valor):
    try:
        p = urlsplit(valor)
        valido = (
            p.scheme == "http" and p.hostname and p.port != 0
            and not (p.username or p.password or p.query or p.fragment or p.path.strip("/"))
            and not any(c.isspace() for c in valor)
        )  # fmt: skip
    except ValueError:
        valido = False
    if not valido:
        raise ValidationError("Indica http://servidor:puerto, sin usuario ni contraseña.")


class ConfigLLM(ModeloConSecreto):
    """Conexión única (pk=1) con el proxy LiteLLM, compatible con la API de OpenAI."""

    class Formato(models.TextChoices):
        ESQUEMA = "esquema", "esquema JSON"
        OBJETO = "objeto", "objeto JSON"
        TEXTO = "texto", "solo instrucciones"

    url = models.CharField(
        "URL base",
        max_length=500,
        validators=[validar_url],
        help_text="Por ejemplo, https://servidor/v1. Con http los documentos viajan sin cifrar.",
    )
    ca_pem = models.TextField(
        "certificado de la autoridad de certificación (CA), en formato PEM",
        blank=True,
        help_text="Vacío: se usan las CA del sistema.",
    )
    ca_sistema = models.BooleanField(
        "confiar también en las CA del sistema",
        default=True,
        help_text="Solo con una CA propia. Si no, se confía únicamente en ella.",
    )
    tls_estricto = models.BooleanField(
        "comprobación estricta de los certificados",
        default=True,
        help_text="Desmárcala solo si «Diagnosticar» lo aconseja: admite CA antiguas. El "
        "certificado se comprueba siempre.",
    )
    proxy_modo = models.CharField(
        "proxy",
        max_length=10,
        choices=[
            ("entorno", "El del entorno, si lo hay"),
            ("ninguno", "Ninguno"),
            ("propio", "El indicado"),
        ],
        default="entorno",
    )
    proxy_url = models.CharField(
        "dirección del proxy",
        max_length=300,
        blank=True,
        validators=[validar_proxy],
        help_text="Por ejemplo, http://proxy:8080, sin usuario ni contraseña.",
    )
    modelo = models.CharField(max_length=200)
    tiempo_maximo = models.PositiveIntegerField(
        "tiempo máximo (s)",
        default=120,
        validators=[MinValueValidator(1), MaxValueValidator(900)],
    )
    concurrencia = models.PositiveSmallIntegerField(
        "llamadas simultáneas",
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
    )

    class Vision(models.TextChoices):
        NUNCA = "nunca", "No enviar imágenes"
        OCR = "ocr", "Solo de las páginas con reconocimiento de texto (OCR)"
        SIEMPRE = "siempre", "De todas las páginas"

    vision = models.CharField(
        "imágenes de página",
        max_length=10,
        choices=Vision,
        default=Vision.NUNCA,
        help_text="Solo para modelos con visión. Envía al servidor del LLM imágenes de los "
        "documentos (DNI, firmas, fotografías…), además del texto.",
    )
    max_imagenes = models.PositiveSmallIntegerField(
        "imágenes por llamada",
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
        help_text="Cada una ocupa contexto, según el modelo.",
    )
    lado_imagen = models.PositiveSmallIntegerField(
        "lado mayor de cada imagen (px)",
        default=1500,
        validators=[MinValueValidator(500), MaxValueValidator(4000)],
    )
    formato = models.CharField(
        "formato de salida",
        max_length=10,
        choices=Formato,
        default=Formato.ESQUEMA,
        help_text="El más estricto que admita el modelo. «Probar conexión» indica cuáles.",
    )
    max_caracteres = models.PositiveIntegerField(
        "caracteres de documento por llamada",
        default=40000,
        validators=[MinValueValidator(1000), MaxValueValidator(2000000)],
        help_text="Unos 3 caracteres por token. Deja sitio en el contexto para la respuesta.",
    )
    max_salida = models.PositiveIntegerField(
        "tokens máximos de salida",
        default=4000,
        validators=[MinValueValidator(100), MaxValueValidator(100000)],
    )

    class Meta:
        verbose_name = "configuración del LLM"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="config_llm_unica")]

    def __str__(self):
        return self.modelo

    def clean(self):
        if self.proxy_modo == "propio" and not self.proxy_url:
            raise ValidationError({"proxy_url": "Indica la dirección del proxy."})

    def proxy(self):
        """Proxy que se usará para llegar al servidor; vacío si ninguno."""
        if self.proxy_modo == "ninguno":
            return ""
        if self.proxy_modo == "propio":
            return self.proxy_url
        p = urlsplit(self.url)
        return proxy_del_entorno(
            p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)
        )


class ConfigAfirma(ModeloConSecreto):
    """Conexión única (pk=1), opcional, con @firma para validar las firmas (N4–N5, #54).

    El secreto es la contraseña de la cuenta o, con certificado, un JSON con el PKCS#12 en
    base64 y su contraseña.
    """

    class Autenticacion(models.TextChoices):
        USUARIO = "usuario", "Usuario y contraseña (UsernameToken)"
        CERTIFICADO = "certificado", "Certificado de la aplicación (BinarySecurityToken)"

    class TipoContrasena(models.TextChoices):
        RESUMEN = "resumen", "Resumen (PasswordDigest)"
        TEXTO = "texto", "Texto (PasswordText)"

    activo = models.BooleanField(
        "validar las firmas con @firma",
        default=False,
        help_text="Sin marcar, las firmas solo se comprueban en la aplicación (confianza no "
        "verificada).",
    )
    url = models.CharField(
        "dirección de los servicios",
        max_length=500,
        validators=[validar_url],
        help_text="Por ejemplo, https://servidor/afirmaws/services/. Se usa el servicio "
        "DSSAfirmaVerify. Distinta en el entorno de pruebas y en el de producción.",
    )
    id_aplicacion = models.CharField(
        "identificador de aplicación", max_length=100, help_text="El del alta en @firma."
    )
    autenticacion = models.CharField(
        "autenticación", max_length=12, choices=Autenticacion, default=Autenticacion.USUARIO
    )
    usuario = models.CharField(
        max_length=200, blank=True, help_text="Solo con usuario y contraseña."
    )
    tipo_contrasena = models.CharField(
        "envío de la contraseña",
        max_length=8,
        choices=TipoContrasena,
        default=TipoContrasena.RESUMEN,
        help_text="Solo con usuario y contraseña. El que indique el alta.",
    )
    parametro = models.CharField(
        "parámetro de la petición",
        max_length=50,
        default="dssXML",
        validators=[RegexValidator(r"\A[A-Za-z_][A-Za-z0-9_]*\Z", "Solo letras, cifras y _.")],
        help_text="Nombre del parámetro de la operación verify en el WSDL del servicio.",
    )
    ca_pem = models.TextField(
        "certificado de la autoridad de certificación (CA), en formato PEM",
        blank=True,
        help_text="Vacío: se usan las CA del sistema.",
    )
    ca_sistema = models.BooleanField(
        "confiar también en las CA del sistema",
        default=True,
        help_text="Solo con una CA propia. Si no, se confía únicamente en ella.",
    )
    tls_estricto = models.BooleanField(
        "comprobación estricta de los certificados",
        default=True,
        help_text="Desmárcala solo si «Diagnosticar» lo aconseja: admite CA antiguas. El "
        "certificado se comprueba siempre.",
    )
    proxy_modo = models.CharField(
        "proxy",
        max_length=10,
        choices=[
            ("entorno", "El del entorno, si lo hay"),
            ("ninguno", "Ninguno"),
            ("propio", "El indicado"),
        ],
        default="entorno",
    )
    proxy_url = models.CharField(
        "dirección del proxy",
        max_length=300,
        blank=True,
        validators=[validar_proxy],
        help_text="Por ejemplo, http://proxy:8080, sin usuario ni contraseña.",
    )
    tiempo_maximo = models.PositiveIntegerField(
        "tiempo máximo (s)", default=30, validators=[MinValueValidator(1), MaxValueValidator(300)]
    )

    class Meta:
        verbose_name = "configuración de @firma"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="config_afirma_unica")]

    def __str__(self):
        return self.url

    def clean(self):
        if self.proxy_modo == "propio" and not self.proxy_url:
            raise ValidationError({"proxy_url": "Indica la dirección del proxy."})
        if self.autenticacion == self.Autenticacion.USUARIO and not self.usuario:
            raise ValidationError({"usuario": "Indica el usuario del alta en @firma."})

    def proxy(self):
        """Proxy que se usará para llegar al servidor; vacío si ninguno."""
        return ConfigLLM.proxy(self)

    @classmethod
    def activa(cls):
        """La configuración si está activa; None si no se valida con @firma."""
        config = cls.actual()
        return config if config and config.activo else None


class LimitesSubida(models.Model):
    """Límites únicos (pk=1). Sin fila guardada se aplican los valores por defecto."""

    max_zip_mb = models.PositiveIntegerField(
        "tamaño máximo del ZIP (MB)",
        default=200,
        validators=[MinValueValidator(1), MaxValueValidator(5000)],
    )
    max_descomprimido_mb = models.PositiveIntegerField(
        "tamaño máximo descomprimido (MB)",
        default=1000,
        validators=[MinValueValidator(1), MaxValueValidator(20000)],
    )
    max_ficheros = models.PositiveIntegerField(
        "máximo de ficheros por ZIP",
        default=200,
        validators=[MinValueValidator(1), MaxValueValidator(5000)],
    )
    max_paginas = models.PositiveIntegerField(
        "máximo de páginas por PDF",
        default=500,
        validators=[MinValueValidator(1), MaxValueValidator(10000)],
    )

    class Meta:
        verbose_name = "límites de subida"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="limites_unicos")]

    def __str__(self):
        return "Límites de subida"

    def clean(self):
        if (self.max_descomprimido_mb or 0) < (self.max_zip_mb or 0):
            raise ValidationError(
                {"max_descomprimido_mb": "No puede ser menor que el tamaño máximo del ZIP."}
            )

    @classmethod
    def actual(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)
