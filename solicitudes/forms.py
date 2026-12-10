from django import forms

from configuracion.models import TipoDocumento, TipoExpediente

from .models import Solicitud


class VariosFicheros(forms.ClearableFileInput):
    allow_multiple_selected = True


class CampoVariosFicheros(forms.FileField):
    widget = VariosFicheros

    def clean(self, data, initial=None):
        ficheros = data or [None]  # sin ficheros, el error habitual de campo obligatorio
        return [super(CampoVariosFicheros, self).clean(f, initial) for f in ficheros]


class ModoMixin(forms.Form):
    ANADIR, SUSTITUIR = "anadir", "sustituir"
    modo = forms.ChoiceField(
        label="Si la solicitud ya tiene documentación",
        choices=[(ANADIR, "Añadir a la que hay"), (SUSTITUIR, "Sustituirla")],
        initial=ANADIR,
        required=False,
        widget=forms.RadioSelect,
    )

    def clean_modo(self):
        return self.cleaned_data["modo"] or self.ANADIR


class AportarForm(ModoMixin):
    ficheros = CampoVariosFicheros(
        label="Ficheros PDF, imágenes o ZIP",
        allow_empty_file=True,  # el mensaje indica cuál
        widget=VariosFicheros(
            attrs={"accept": ".zip,.pdf,.jpg,.jpeg,.png,.tif,.tiff,.webp,.heic", "multiple": True}
        ),
    )
    field_order = ["ficheros", "modo"]


class SubidaForm(ModoMixin):
    field_order = ["ficheros", "modo"]
    ficheros = CampoVariosFicheros(
        label="Ficheros ZIP",
        allow_empty_file=True,  # la ingesta da un mensaje por fichero
        widget=VariosFicheros(attrs={"accept": ".zip", "multiple": True}),
        help_text="El nombre debe empezar por el número de expediente: AAAA-TTTTTT-NNNNNN, por "
        "ejemplo 2026-URB_01-000001.",
    )


class FiltroForm(forms.Form):
    numero = forms.CharField(label="Número", required=False)
    tipo = forms.ModelChoiceField(
        TipoExpediente.objects.all(), required=False, empty_label="Todos", to_field_name="codigo"
    )
    estado = forms.ChoiceField(choices=[("", "Todos"), *Solicitud.Estado.choices], required=False)


class TipoForm(forms.Form):
    tipo = forms.ModelChoiceField(
        TipoDocumento.objects.none(),
        label="Tipo de documento",
        required=False,
        empty_label="Ninguno de los esperados",
    )

    def __init__(self, tipo_expediente, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tipo"].queryset = TipoDocumento.objects.filter(
            esperados__tipo_expediente=tipo_expediente
        )


class InformeForm(forms.Form):
    texto = forms.CharField(
        label="Texto del informe", max_length=200000, widget=forms.Textarea(attrs={"rows": 28})
    )
    edicion = forms.IntegerField(min_value=0, max_value=2**31 - 2, widget=forms.HiddenInput)

    def clean_texto(self):
        # Los navegadores envían los saltos de línea como CRLF.
        return self.cleaned_data["texto"].replace("\r\n", "\n")
