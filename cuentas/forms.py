from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError

from auditoria.registro import registrar

from . import intentos
from .models import ConfigLDAP
from .secretos import FormularioConSecreto


class AccesoForm(AuthenticationForm):
    def clean(self):
        usuario = self.cleaned_data.get("username")
        if not usuario or not self.cleaned_data.get("password"):
            return super().clean()
        marcas = intentos.anotar(self.request, usuario)
        if marcas is None:
            registrar("acceso bloqueado", request=self.request)
            raise ValidationError(
                "Demasiados intentos. Espera unos minutos y vuelve a probar.", code="bloqueado"
            )
        datos = super().clean()  # lanza un error si no se acierta
        intentos.acierto(marcas)
        return datos

    def get_invalid_login_error(self):
        if getattr(self.request, "directorio_caido", False):
            return ValidationError(
                "El servicio de directorio no está disponible. Inténtalo más tarde.",
                code="directorio_caido",
            )
        return super().get_invalid_login_error()


class ConfigLDAPForm(FormularioConSecreto):
    DESTINO = {"servidor", "puerto", "cifrado", "ca_pem", "ca_sistema", "usuario_enlace"}

    usuario_prueba = forms.CharField(
        label="Cuenta de prueba", required=False, help_text="Solo para «Probar conexión»."
    )

    class Meta:
        model = ConfigLDAP
        fields = [
            "activo", "servidor", "puerto", "cifrado", "ca_pem", "ca_sistema", "base_dn",
            "usuario_enlace",
            "clave", "grupo_gestores", "grupo_admins", "tiempo_maximo",
        ]  # fmt: skip

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["clave"].label = "Contraseña de enlace"
