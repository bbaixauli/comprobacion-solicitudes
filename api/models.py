import hashlib
import ipaddress
import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

PREFIJO = "sol_"


def huella(clave):
    # Basta un resumen simple: la clave tiene 256 bits aleatorios, no se puede adivinar.
    return hashlib.sha256(clave.encode()).hexdigest()


def validar_redes(valor):
    for red in valor.split():
        try:
            ipaddress.ip_network(red)
        except ValueError as e:
            raise ValidationError(
                f"«{red}» no es una dirección ni una red. Escribe, por ejemplo, 10.1.2.3 o "
                "10.1.0.0/16."
            ) from e


class ConfigAPI(models.Model):
    """Configuración única (pk=1). Sin fila guardada, la API está desactivada."""

    activa = models.BooleanField("API activa", default=False)
    max_dias = models.PositiveIntegerField(
        "duración máxima de un token (días)",
        default=365,
        validators=[MinValueValidator(1), MaxValueValidator(1825)],
    )
    max_cola = models.PositiveIntegerField(
        "tareas en espera a partir de las que se rechazan envíos",
        default=5000,
        validators=[MinValueValidator(1), MaxValueValidator(1000000)],
    )
    min_disco = models.PositiveSmallIntegerField(
        "espacio libre mínimo en disco (%)",
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(90)],
    )

    class Meta:
        verbose_name = "configuración de la API"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="config_api_unica")]

    def __str__(self):
        return "API"

    @classmethod
    def actual(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)


class TokenAPI(models.Model):
    """Permite enviar documentación. No es un usuario: no puede entrar ni consultar nada más.

    No se borra: las aportaciones conservan su origen.
    """

    nombre = models.CharField(max_length=100, unique=True)
    inicio = models.CharField(max_length=12, editable=False)
    huella = models.CharField(max_length=64, unique=True, editable=False)
    caduca = models.DateField(help_text="Último día en que funciona.")
    puede_sustituir = models.BooleanField(
        "puede sustituir documentación",
        default=False,
        help_text="Si no, solo puede añadir.",
    )
    # Explícito: una lista que se queda vacía no debe convertirse en «todos».
    todos_los_tipos = models.BooleanField("todos los tipos de expediente", default=False)
    tipos = models.ManyToManyField(
        "configuracion.TipoExpediente", blank=True, verbose_name="tipos de expediente permitidos"
    )
    redes = models.TextField(
        "direcciones permitidas",
        blank=True,
        validators=[validar_redes],
        help_text="IP o redes, una por línea. Vacío: cualquiera.",
    )
    por_minuto = models.PositiveIntegerField(
        "peticiones por minuto",
        default=60,
        validators=[MinValueValidator(1), MaxValueValidator(10000)],
    )
    creado = models.DateTimeField(auto_now_add=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.SET_NULL, null=True, related_name="+", editable=False
    )
    revocado = models.DateTimeField(null=True, editable=False)
    ultimo_uso = models.DateTimeField(null=True, editable=False)
    ultima_ip = models.GenericIPAddressField(null=True, editable=False)

    class Meta:
        verbose_name = "token"
        ordering = ["nombre"]

    def __str__(self):
        return f"{self.nombre} (automático)"

    def generar(self):
        """Asigna una clave nueva y la devuelve: es la única vez que se conoce."""
        clave = PREFIJO + secrets.token_urlsafe(32)
        self.huella, self.inicio = huella(clave), clave[:10]
        return clave

    @property
    def vigente(self):
        return self.revocado is None and self.caduca >= timezone.localdate()

    @property
    def caducado(self):
        return self.caduca < timezone.localdate()

    def admite_ip(self, ip):
        if not self.redes.strip():
            return True
        return ip is not None and any(
            ipaddress.ip_address(ip) in ipaddress.ip_network(red) for red in self.redes.split()
        )

    def admite_tipo(self, codigo):
        return self.todos_los_tipos or self.tipos.filter(codigo=codigo).exists()
