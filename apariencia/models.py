import hashlib
import logging

from django.conf import settings
from django.core.validators import RegexValidator, URLValidator
from django.db import DatabaseError, models
from django.db.models import Q

from .tokens import FUENTE, FUENTE_MONO, TOKENS

color = RegexValidator(r"\A#[0-9a-f]{6}\Z", "Escribe el color como #rrggbb, por ejemplo #1f3a5f.")
# Solo nombres de fuente: sin «;», llaves ni barras que permitan añadir otras reglas CSS.
fuentes = RegexValidator(
    r"""\A[\w ,"'.-]+\Z""",
    'Solo nombres de fuentes separados por comas, por ejemplo: "Trebuchet MS", Arial, sans-serif.',
)
log = logging.getLogger(__name__)
AVISO_ACCESO = "Uso reservado al personal autorizado. La actividad queda registrada."


class Apariencia(models.Model):
    """Apariencia única (pk=1). Sin fila guardada se usan los valores por defecto."""

    # Los colores se añaden después de la clase, uno por token.
    fuente = models.CharField(
        "fuente principal", max_length=200, default=FUENTE, validators=[fuentes],
        help_text="Lista de fuentes en orden de preferencia. No se descargan fuentes: deben "
        "estar instaladas en los equipos.",
    )  # fmt: skip
    fuente_mono = models.CharField(
        "fuente para código", max_length=200, default=FUENTE_MONO, validators=[fuentes]
    )
    # Nombre en disco («<huella>.<ext>»); el fichero está en DATOS_DIR/apariencia.
    logo = models.CharField(max_length=80, blank=True)
    favicon = models.CharField(max_length=80, blank=True)
    nombre_aplicacion = models.CharField(
        "nombre de la aplicación", max_length=100, default=settings.NOMBRE_APLICACION
    )
    organizacion = models.CharField(
        "organización", max_length=100, blank=True,
        help_text="Se añade al título de las páginas y es el texto alternativo del logo.",
    )  # fmt: skip
    aviso_acceso = models.CharField(
        "aviso en la pantalla de acceso", max_length=300, blank=True, default=AVISO_ACCESO
    )
    url_ayuda = models.URLField(
        "dirección de la ayuda", blank=True, validators=[URLValidator(schemes=["http", "https"])]
    )
    unidad_responsable = models.CharField("unidad responsable", max_length=200, blank=True)
    url_accesibilidad = models.URLField(
        "dirección de la declaración de accesibilidad", blank=True,
        validators=[URLValidator(schemes=["http", "https"])],
    )  # fmt: skip
    soporte = models.CharField(
        "canal de soporte", max_length=200, blank=True,
        help_text="Por ejemplo, la extensión o el correo del centro de atención.",
    )  # fmt: skip

    class Meta:
        verbose_name = "apariencia"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="apariencia_unica")]

    def __str__(self):
        return "Apariencia"

    @classmethod
    def actual(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    @classmethod
    def para_mostrar(cls):
        """Como actual(), pero sin base de datos (por ejemplo, antes de migrar) usa los valores
        por defecto: la apariencia no debe impedir que se vea ninguna página."""
        try:
            return cls.actual()
        except DatabaseError:
            log.warning("No se puede leer la apariencia; se usa la de por defecto", exc_info=True)
            return cls(pk=1)

    def colores(self):
        return {t.campo: getattr(self, t.campo) for t in TOKENS}

    def css(self):
        lineas = [f"  --{t.variable}: {getattr(self, t.campo)};" for t in TOKENS]
        lineas += [f"  --fuente: {self.fuente};", f"  --fuente-mono: {self.fuente_mono};"]
        return ":root {\n" + "\n".join(lineas) + "\n}\n"

    def version(self):
        return hashlib.sha256(self.css().encode()).hexdigest()[:16]

    def restablecer(self):
        """Colores, fuentes e imágenes por defecto. Los textos se conservan."""
        for t in TOKENS:
            setattr(self, t.campo, t.defecto)
        self.fuente, self.fuente_mono = FUENTE, FUENTE_MONO
        self.logo = self.favicon = ""


for _t in TOKENS:
    Apariencia.add_to_class(
        _t.campo,
        models.CharField(
            _t.etiqueta, max_length=7, default=_t.defecto, validators=[color], help_text=_t.ayuda
        ),
    )
