"""Piezas comunes de las configuraciones que guardan una contraseña o clave cifrada."""

from django import forms
from django.db import models

from .cifrado import cifrar, descifrar


class ModeloConSecreto(models.Model):
    clave_cifrada = models.TextField(editable=False)

    class Meta:
        abstract = True

    @classmethod
    def actual(cls):
        return cls.objects.filter(pk=1).first()

    @property
    def clave(self):
        return descifrar(self.clave_cifrada)

    @clave.setter
    def clave(self, valor):
        self.clave_cifrada = cifrar(valor)


class FormularioConSecreto(forms.ModelForm):
    clave = forms.CharField(
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="Vacía: se conserva la actual.",
    )

    # Al cambiar el destino hay que volver a escribir la clave: así no se puede enviar la
    # guardada a un servidor distinto.
    DESTINO = frozenset()

    def clean(self):
        datos = super().clean()
        # El diagnóstico no envía la clave, así que no hace falta.
        if "diagnosticar" in self.data:
            return datos
        if not datos.get("clave"):
            if not self.instance.clave_cifrada:
                self.add_error("clave", "La contraseña es obligatoria.")
            elif self.DESTINO & set(self.changed_data):
                self.add_error(
                    "clave",
                    "Al cambiar los datos de la conexión hay que volver a escribir la contraseña.",
                )
        return datos

    def _post_clean(self):
        super()._post_clean()
        if self.cleaned_data.get("clave"):
            self.instance.clave = self.cleaned_data["clave"]
        self.instance.pk = 1
