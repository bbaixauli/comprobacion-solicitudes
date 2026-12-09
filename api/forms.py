from datetime import timedelta

from django import forms
from django.utils import timezone

from .models import ConfigAPI, TokenAPI


class ConfigForm(forms.ModelForm):
    class Meta:
        model = ConfigAPI
        fields = ["activa", "max_dias", "max_cola", "min_disco"]


class TokenForm(forms.ModelForm):
    class Meta:
        model = TokenAPI
        fields = [
            "nombre", "caduca", "todos_los_tipos", "tipos", "puede_sustituir", "redes",
            "por_minuto",
        ]  # fmt: skip
        widgets = {
            "caduca": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "tipos": forms.CheckboxSelectMultiple,
            "redes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, max_dias, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_dias = max_dias

    def clean_caduca(self):
        caduca, hoy = self.cleaned_data["caduca"], timezone.localdate()
        if caduca < hoy:
            raise forms.ValidationError("Elige una fecha a partir de hoy.")
        if caduca > hoy + timedelta(days=self.max_dias):
            raise forms.ValidationError(
                f"Elige una fecha de como máximo dentro de {self.max_dias} días."
            )
        return caduca

    def clean(self):
        datos = super().clean()
        if bool(datos.get("tipos")) == bool(datos.get("todos_los_tipos")) and not self.errors:
            self.add_error("tipos", "Elige todos los tipos o al menos uno, pero no ambas cosas.")
        return datos
