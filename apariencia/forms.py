from django import forms

from . import imagenes
from .contraste import comprobar
from .models import Apariencia
from .tokens import TOKENS

GRUPOS = (
    ("Identidad", ["nombre_aplicacion", "organizacion", "logo_nuevo", "quitar_logo",
                   "favicon_nuevo", "quitar_favicon"]),
    *[(g, [t.campo for t in TOKENS if t.grupo == g])
      for g in dict.fromkeys(t.grupo for t in TOKENS)],
    ("Tipografía", ["fuente", "fuente_mono"]),
    ("Textos", ["aviso_acceso", "url_ayuda", "unidad_responsable", "url_accesibilidad",
                "soporte"]),
)  # fmt: skip
AYUDA_IMAGEN = "SVG, PNG o WebP de hasta 512 KB. "


class AparienciaForm(forms.ModelForm):
    logo_nuevo = forms.FileField(
        label="Logo",
        required=False,
        help_text=AYUDA_IMAGEN + "Va sobre la cabecera, de color: usa la versión en negativo "
        "(blanca). Se muestra a 40 píxeles de alto.",
        widget=forms.ClearableFileInput(attrs={"accept": ".svg,.png,.webp"}),
    )
    quitar_logo = forms.BooleanField(label="Usar el logo genérico", required=False)
    favicon_nuevo = forms.FileField(
        label="Icono de la pestaña (favicon)",
        required=False,
        help_text=AYUDA_IMAGEN + "Cuadrado, preferiblemente SVG.",
        widget=forms.ClearableFileInput(attrs={"accept": ".svg,.png,.webp"}),
    )
    quitar_favicon = forms.BooleanField(label="Sin icono propio", required=False)

    class Meta:
        model = Apariencia
        fields = [
            "nombre_aplicacion", "organizacion", *(t.campo for t in TOKENS), "fuente",
            "fuente_mono", "aviso_acceso", "url_ayuda", "unidad_responsable",
            "url_accesibilidad", "soporte",
        ]  # fmt: skip
        widgets = {"aviso_acceso": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for t in TOKENS:
            self.fields[t.campo].widget.attrs.update(
                {"data-token": t.variable, "pattern": "#[0-9a-fA-F]{6}", "size": 8,
                 "spellcheck": "false", "autocomplete": "off"}
            )  # fmt: skip
        for campo in ("fuente", "fuente_mono"):
            self.fields[campo].widget.attrs["data-token"] = campo.replace("_", "-")

    def clean(self):
        datos = super().clean()
        for t in TOKENS:
            if datos.get(t.campo):
                datos[t.campo] = datos[t.campo].strip().lower()
        return datos

    def _imagen(self, campo):
        fichero = self.cleaned_data.get(campo)
        if not fichero:
            return None
        try:
            return imagenes.guardar(fichero)
        except imagenes.ImagenNoValida as e:
            raise forms.ValidationError(str(e)) from e

    def clean_logo_nuevo(self):
        return self._imagen("logo_nuevo")

    def clean_favicon_nuevo(self):
        return self._imagen("favicon_nuevo")

    def save(self, commit=True):
        a = super().save(commit=False)
        for campo in ("logo", "favicon"):
            if self.cleaned_data.get(f"{campo}_nuevo"):
                setattr(a, campo, self.cleaned_data[f"{campo}_nuevo"])
            elif self.cleaned_data.get(f"quitar_{campo}"):
                setattr(a, campo, "")
        if commit:
            a.save()
        return a

    def grupos(self):
        return [(titulo, [self[c] for c in campos]) for titulo, campos in GRUPOS]


def contrastes_insuficientes(apariencia):
    return [r for r in comprobar(apariencia.colores()) if not r.cumple]
