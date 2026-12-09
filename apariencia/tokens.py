"""Tokens de color del manual de estilos (§3.1), con la paleta genérica y la de Valladolid.

La genérica es la de por defecto, parecida a la original de la aplicación. La de Valladolid es la
del manual y se documenta en docs/apariencia.md.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Token:
    campo: str
    variable: str
    etiqueta: str
    ayuda: str
    grupo: str
    defecto: str
    valladolid: str


TOKENS = (
    Token("color_marca", "color-marca", "Marca", "Cabecera, botón principal y elemento activo.",
          "Marca", "#1f3a5f", "#980046"),
    Token("color_marca_oscuro", "color-marca-oscuro", "Marca oscuro",
          "Botón principal al pasar el ratón.", "Marca", "#142840", "#4e1036"),
    Token("color_marca_suave", "color-marca-suave", "Marca suave",
          "Fondo de la sección activa y de las cabeceras de tabla.", "Marca", "#eaf0f7",
          "#fbeff4"),
    Token("color_enlace", "color-enlace", "Enlace", "Enlaces en el texto.", "Marca", "#1f4f8a",
          "#7a0038"),
    Token("color_texto", "color-texto", "Texto", "Texto principal.", "Texto y fondos", "#1d2733",
          "#1f1a1c"),
    Token("color_texto_secundario", "color-texto-secundario", "Texto secundario",
          "Ayudas y datos complementarios.", "Texto y fondos", "#56616f", "#5c5458"),
    Token("color_borde_control", "color-borde-control", "Borde de los controles",
          "Campos y casillas.", "Texto y fondos", "#7b8594", "#8a8286"),
    Token("color_fondo", "color-fondo", "Fondo de página", "", "Texto y fondos", "#f6f7f9",
          "#ffffff"),
    Token("color_fondo_alt", "color-fondo-alt", "Fondo de paneles",
          "Formularios, tablas y tarjetas.", "Texto y fondos", "#ffffff", "#f6f3f4"),
    Token("color_foco", "color-foco", "Foco", "Anillo que señala el elemento activo con el "
          "teclado.", "Estados", "#005fcc", "#005fcc"),
    Token("color_error", "color-error", "Error", "Errores y botones de borrar.", "Estados",
          "#b3261e", "#b3261e"),
    Token("color_exito", "color-exito", "Éxito", "Confirmaciones.", "Estados", "#17632f",
          "#1e6b3a"),
    Token("color_aviso", "color-aviso", "Aviso", "Advertencias.", "Estados", "#8a5a00",
          "#8a5a00"),
    Token("color_info", "color-info", "Información", "Mensajes informativos.", "Estados",
          "#0b5c8a", "#0b5c8a"),
)  # fmt: skip

FUENTE = 'system-ui, "Segoe UI", Roboto, Arial, sans-serif'
FUENTE_MONO = "ui-monospace, Consolas, monospace"
FUENTE_VALLADOLID = '"Trebuchet MS", "Segoe UI", Arial, sans-serif'
FUENTE_MONO_VALLADOLID = 'Consolas, "Courier New", monospace'
BLANCO = "#ffffff"
