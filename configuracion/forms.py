from django import forms

from cuentas.secretos import FormularioConSecreto

from . import plantilla
from .models import (
    CampoDocumento,
    ConfigLLM,
    DocumentoEsperado,
    LimitesSubida,
    TipoDocumento,
    TipoExpediente,
)


class TipoExpedienteForm(forms.ModelForm):
    confirmar = forms.BooleanField(
        label="Confirmo el borrado de las solicitudes ya vencidas", required=False
    )

    class Meta:
        model = TipoExpediente
        fields = [
            "codigo", "nombre", "descripcion", "prompt_informe", "conservacion",
            "conservacion_dias", "activo",
        ]  # fmt: skip
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 3}),
            "prompt_informe": forms.Textarea(attrs={"rows": 14}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # El código enlaza con los números de expediente. Deshabilitado, se ignora lo enviado.
        self.fields["codigo"].disabled = self.instance.pk is not None
        campo = self.fields["prompt_informe"]
        campo.widget.attrs["placeholder"] = plantilla.PREDEFINIDO
        lista = "; ".join(f"{{{{{n}}}}}: {d}" for n, d in plantilla.VARIABLES.items())
        campo.help_text = (
            f"Variables: {lista}. Si no usas ninguna de datos, se añade {{{{informacion}}}} al "
            "final. Vacío: se usa el texto de ejemplo."
        )

    def clean(self):
        from operacion.conservacion import dias_de, vencidas_de
        from operacion.models import ConfigConservacion

        datos = super().clean()
        propio = datos.get("conservacion") == TipoExpediente.Conservacion.DIAS
        if propio and not datos.get("conservacion_dias") and not self.errors:
            self.add_error("conservacion_dias", "Indica los días del plazo propio.")
        if not self.errors and self.instance.pk and "conservacion" in "".join(self.changed_data):
            nuevo = TipoExpediente(
                conservacion=datos["conservacion"], conservacion_dias=datos["conservacion_dias"]
            )
            dias = dias_de(nuevo, ConfigConservacion.actual())
            total = vencidas_de(self.instance, dias).count()
            if total and not datos["confirmar"]:
                self.add_error("confirmar", f"Con este plazo se borrarían ya {total} solicitudes.")
        return datos

    def clean_prompt_informe(self):
        prompt = self.cleaned_data["prompt_informe"]
        try:
            plantilla.comprobar(prompt)
        except plantilla.VariableDesconocida as e:
            raise forms.ValidationError(str(e)) from e
        return prompt


class ImportarForm(forms.Form):
    fichero = forms.FileField(
        label="Fichero de Excel (.xlsx)",
        widget=forms.ClearableFileInput(attrs={"accept": ".xlsx"}),
    )
    confirmar = forms.BooleanField(
        label="Si cambia algún plazo de conservación, confirmo el borrado de las solicitudes ya "
        "vencidas",
        required=False,
    )


class ClonarForm(forms.ModelForm):
    class Meta:
        model = TipoExpediente
        fields = ["codigo", "nombre"]


class TipoDocumentoForm(forms.ModelForm):
    class Meta:
        model = TipoDocumento
        fields = ["nombre", "descripcion", "generar_resumen", "pregunta", "extensiones"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 3}),
            "pregunta": forms.Textarea(attrs={"rows": 2}),
        }


class ConfigLLMForm(FormularioConSecreto):
    DESTINO = {"url", "ca_pem", "ca_sistema", "tls_estricto", "proxy_modo", "proxy_url"}

    class Meta:
        model = ConfigLLM
        fields = [
            "url", "clave", "ca_pem", "ca_sistema", "tls_estricto", "proxy_modo", "proxy_url",
            "modelo", "formato", "max_caracteres", "max_salida",
            "vision", "max_imagenes", "lado_imagen",
            "tiempo_maximo", "concurrencia",
        ]  # fmt: skip

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["clave"].label = "Clave de API"


class LimitesForm(forms.ModelForm):
    class Meta:
        model = LimitesSubida
        fields = ["max_zip_mb", "max_descomprimido_mb", "max_ficheros", "max_paginas"]


EsperadosFormSet = forms.inlineformset_factory(
    TipoExpediente,
    DocumentoEsperado,
    fields=["tipo_documento", "obligatorio", "descripcion", "orden"],
    extra=0,
)
CamposFormSet = forms.inlineformset_factory(
    TipoDocumento,
    CampoDocumento,
    fields=["clave", "etiqueta", "tipo", "descripcion", "orden"],
    extra=0,
)
