from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q

from .secretos import ModeloConSecreto


class Usuario(AbstractUser):
    class Rol(models.TextChoices):
        NINGUNO = "", "Sin acceso"
        GESTOR = "gestor", "Gestión"
        ADMIN = "admin", "Administración"

    rol = models.CharField(max_length=10, choices=Rol, default=Rol.NINGUNO, blank=True)
    # objectGUID identifica a la persona aunque cambie su nombre de usuario. Vacío: cuenta local.
    guid_ad = models.UUIDField("objectGUID", null=True, blank=True, unique=True, editable=False)

    @property
    def es_local(self):
        return self.guid_ad is None

    @property
    def es_gestor(self):
        """El perfil de administración incluye todo lo que permite el de gestión."""
        return self.is_active and self.rol in (self.Rol.GESTOR, self.Rol.ADMIN)

    @property
    def es_admin(self):
        return self.is_active and self.rol == self.Rol.ADMIN


class IntentoAcceso(models.Model):
    clave = models.CharField(max_length=64)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "intento de acceso"
        indexes = [models.Index(fields=["clave", "fecha"])]

    def __str__(self):
        return str(self.fecha)


class ConfigLDAP(ModeloConSecreto):
    """Configuración única (pk=1) de Active Directory."""

    class Cifrado(models.TextChoices):
        LDAPS = "ldaps", "LDAP cifrado (LDAPS)"
        STARTTLS = "starttls", "StartTLS"
        NINGUNO = "ninguno", "Sin cifrar (no recomendado)"

    activo = models.BooleanField("acceso por Active Directory activo", default=False)
    servidor = models.CharField(
        max_length=255,
        validators=[
            RegexValidator(
                r"\A[A-Za-z0-9.-]+\Z", "Escribe solo el nombre o la dirección IP, sin ldap://."
            )
        ],
    )
    puerto = models.PositiveIntegerField(
        default=636, validators=[MinValueValidator(1), MaxValueValidator(65535)]
    )
    cifrado = models.CharField(
        max_length=10,
        choices=Cifrado,
        default=Cifrado.LDAPS,
        help_text="Sin cifrar, las contraseñas viajan en claro por la red: úsalo solo en una red "
        "de confianza y mientras no funcione el certificado. Suele ser el puerto 389.",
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
    base_dn = models.CharField("nombre distintivo (DN) base de las cuentas", max_length=500)
    usuario_enlace = models.CharField(
        "cuenta de enlace", max_length=500, help_text="DN o cuenta@dominio, de solo lectura."
    )
    grupo_gestores = models.CharField("DN del grupo con perfil de gestión", max_length=500)
    grupo_admins = models.CharField("DN del grupo con perfil de administración", max_length=500)
    tiempo_maximo = models.PositiveIntegerField(
        "tiempo máximo (s)",
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(30)],
    )

    class Meta:
        verbose_name = "configuración LDAP"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="config_ldap_unica")]

    def __str__(self):
        return self.servidor
