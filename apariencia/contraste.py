"""Contraste según WCAG 2.1 (luminancia relativa) y combinaciones que exige el manual (§3.1)."""

from dataclasses import dataclass

from .tokens import BLANCO

TEXTO, NO_TEXTO = 4.5, 3.0  # WCAG 1.4.3 y 1.4.11

# (color, fondo, mínimo, descripción). Los nombres son campos del modelo o BLANCO.
REGLAS = (
    ("color_texto", "color_fondo", TEXTO, "Texto sobre el fondo de página"),
    ("color_texto", "color_fondo_alt", TEXTO, "Texto sobre los paneles"),
    ("color_texto", "color_marca_suave", TEXTO, "Texto sobre la sección activa"),
    ("color_texto_secundario", "color_fondo", TEXTO, "Texto secundario sobre el fondo"),
    ("color_texto_secundario", "color_fondo_alt", TEXTO, "Texto secundario sobre los paneles"),
    ("color_enlace", "color_fondo", TEXTO, "Enlace sobre el fondo de página"),
    ("color_enlace", "color_fondo_alt", TEXTO, "Enlace sobre los paneles"),
    ("color_marca", "color_fondo_alt", TEXTO, "Botón secundario (marca sobre panel)"),
    (BLANCO, "color_marca", TEXTO, "Cabecera y botón principal (blanco sobre marca)"),
    (BLANCO, "color_marca_oscuro", TEXTO, "Botón principal al pasar el ratón"),
    (BLANCO, "color_error", TEXTO, "Botón de borrar (blanco sobre error)"),
    ("color_error", "color_fondo_alt", TEXTO, "Mensajes de error"),
    ("color_exito", "color_fondo_alt", TEXTO, "Mensajes de éxito"),
    ("color_aviso", "color_fondo_alt", TEXTO, "Advertencias"),
    ("color_info", "color_fondo_alt", TEXTO, "Mensajes informativos"),
    ("color_borde_control", "color_fondo_alt", NO_TEXTO, "Borde de los controles"),
    ("color_foco", "color_fondo", NO_TEXTO, "Foco sobre el fondo de página"),
    ("color_foco", "color_fondo_alt", NO_TEXTO, "Foco sobre los paneles"),
)


@dataclass(frozen=True)
class Resultado:
    descripcion: str
    color: str
    fondo: str
    valor: float
    minimo: float

    @property
    def cumple(self):
        return self.valor >= self.minimo


def luminancia(color):
    canales = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in canales)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(a, b):
    claro, oscuro = sorted((luminancia(a), luminancia(b)), reverse=True)
    return (claro + 0.05) / (oscuro + 0.05)


def comprobar(colores):
    """colores: {campo: "#rrggbb"}. Devuelve un Resultado por regla."""
    valor = {BLANCO: BLANCO} | colores
    return [
        Resultado(d, valor[c], valor[f], contraste(valor[c], valor[f]), m) for c, f, m, d in REGLAS
    ]
