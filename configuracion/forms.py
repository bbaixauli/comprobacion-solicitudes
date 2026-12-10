import base64
import json

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from django import forms

from cuentas.cifrado import ErrorCifrado
from cuentas.secretos import FormularioConSecreto

from . import plantilla
from .models import (
    CampoDocumento,
    ConfigAfirma,
    ConfigLLM,
    DocumentoEsperado,
    LimitesSubida,
    TipoDocumento,
    TipoExpediente,
)


def mayusculas(codigo):
    """Código del tipo en mayúsculas: urb_01 y URB_01 son el mismo."""
    return codigo.upper() if codigo.isascii() else codigo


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

    def clean_codigo(self):
        return mayusculas(self.cleaned_data["codigo"])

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

    def clean_codigo(self):
        return mayusculas(self.cleaned_data["codigo"])


class TipoDocumentoForm(forms.ModelForm):
    class Meta:
        model = TipoDocumento
        fields = ["nombre", "descripcion", "generar_resumen", "pregunta", "extensiones"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 3}),
            "pregunta": forms.Textarea(attrs={"rows": 2}),
        }


class ConfigAfirmaForm(FormularioConSecreto):
    DESTINO = {
        "url", "ca_pem", "ca_sistema", "tls_estricto", "proxy_modo", "proxy_url",
        "autenticacion", "usuario",
    }  # fmt: skip
    MAX_CERTIFICADO = 64 * 1024

    certificado = forms.FileField(
        label="Certificado de la aplicación (PKCS#12: .p12 o .pfx)",
        required=False,
        help_text="Solo con certificado. Vacío: se conserva el actual.",
    )

    class Meta:
        model = ConfigAfirma
        fields = [
            "activo", "url", "id_aplicacion", "autenticacion", "usuario", "tipo_contrasena",
            "parametro", "ca_pem", "ca_sistema", "tls_estricto", "proxy_modo", "proxy_url",
            "tiempo_maximo",
        ]  # fmt: skip

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["clave"].label = "Contraseña de la cuenta o del certificado"

    def _guardado(self):
        """PKCS#12 y contraseña guardados, si la configuración actual es con certificado."""
        if (
            self.instance.clave_cifrada
            and self.instance.autenticacion == ConfigAfirma.Autenticacion.CERTIFICADO
        ):
            try:
                datos = json.loads(self.instance.clave)
                return base64.b64decode(datos["pkcs12"]), datos["clave"]
            except (ValueError, KeyError, TypeError, ErrorCifrado):
                pass
        return None, ""

    def clean(self):
        datos = super().clean()
        if "diagnosticar" in self.data:
            return datos
        if datos.get("autenticacion") != ConfigAfirma.Autenticacion.CERTIFICADO:
            return datos
        guardado, contrasena = self._guardado()
        fichero = datos.get("certificado")
        contenido = fichero.read(self.MAX_CERTIFICADO + 1) if fichero else guardado
        contrasena = datos.get("clave") or contrasena
        if not contenido:
            self.add_error("certificado", "Sube el certificado de la aplicación.")
        elif len(contenido) > self.MAX_CERTIFICADO:
            self.add_error("certificado", "El certificado no puede superar 64 KB.")
        else:
            try:
                clave, cert, _ = pkcs12.load_key_and_certificates(
                    contenido, contrasena.encode() or None
                )
            except ValueError:
                self.add_error(
                    "certificado", "No se puede abrir el certificado con esa contraseña."
                )
            else:
                if cert is None or not isinstance(clave, rsa.RSAPrivateKey):
                    self.add_error(
                        "certificado", "Debe contener el certificado y su clave privada RSA."
                    )
                else:
                    self._secreto = json.dumps(
                        {"pkcs12": base64.b64encode(contenido).decode(), "clave": contrasena}
                    )
        return datos

    def _post_clean(self):
        super()._post_clean()
        if secreto := getattr(self, "_secreto", None):
            self.instance.clave = secreto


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
