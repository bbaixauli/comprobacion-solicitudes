import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apariencia import imagenes
from apariencia.contraste import comprobar, contraste
from apariencia.models import Apariencia
from apariencia.tokens import FUENTE_MONO_VALLADOLID, FUENTE_VALLADOLID, TOKENS
from auditoria.models import Evento

pytestmark = pytest.mark.django_db

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><use href="#a"/></svg>'


def datos(**cambios):
    """Formulario completo con los valores actuales."""
    a = Apariencia.actual()
    base = {t.campo: getattr(a, t.campo) for t in TOKENS} | {
        "fuente": a.fuente, "fuente_mono": a.fuente_mono,
        "nombre_aplicacion": a.nombre_aplicacion, "organizacion": a.organizacion,
        "aviso_acceso": a.aviso_acceso, "url_ayuda": "", "unidad_responsable": "",
        "url_accesibilidad": "", "soporte": "",
    }  # fmt: skip
    return base | cambios


def valladolid():
    return datos(
        **{t.campo: t.valladolid for t in TOKENS},
        fuente=FUENTE_VALLADOLID,
        fuente_mono=FUENTE_MONO_VALLADOLID,
        organizacion="Ayuntamiento de Valladolid",
    )


def subir(nombre, contenido):
    return SimpleUploadedFile(nombre, contenido)


# --- Contraste


@pytest.mark.parametrize(
    ("color", "esperado"),
    # Los del manual (§3.1), calculados con la fórmula de WCAG 2.1.
    [("#980046", 8.67), ("#4e1036", 14.47), ("#7a0038", 11.14), ("#1f1a1c", 17.17),
     ("#8a8286", 3.74), ("#005fcc", 5.98), ("#b3261e", 6.54), ("#666666", 5.74)],
)  # fmt: skip
def test_contraste_como_el_manual(color, esperado):
    assert round(contraste(color, "#ffffff"), 2) == esperado


@pytest.mark.parametrize("paleta", ["defecto", "valladolid"])
def test_las_dos_paletas_cumplen(paleta):
    resultados = comprobar({t.campo: getattr(t, paleta) for t in TOKENS})
    assert [r.descripcion for r in resultados if not r.cumple] == []


def test_los_valores_por_defecto_coinciden_con_la_hoja_de_estilos(settings):
    css = (settings.BASE_DIR / "estaticos/estilo.css").read_text()
    for t in TOKENS:
        assert f"--{t.variable}: {t.defecto};" in css, t.variable


# --- Hoja de tema


def test_tema_css_publico_y_con_cache_por_version(client):
    a = Apariencia.actual()
    r = client.get("/tema.css")
    assert r.status_code == 200 and r["Content-Type"].startswith("text/css")
    assert "--color-marca: #1f3a5f;" in r.content.decode()
    assert r["Cache-Control"] == "no-cache"
    r = client.get(f"/tema.css?v={a.version()}")
    assert r["Cache-Control"] == "public, max-age=31536000, immutable"


def test_las_paginas_enlazan_la_version_actual(admin):
    html = admin.get("/").content.decode()
    assert f'href="/tema.css?v={Apariencia.actual().version()}"' in html
    admin.post("/admin/apariencia/", datos(color_marca="#980046"))
    html = admin.get("/").content.decode()
    nueva = Apariencia.actual().version()
    assert f'href="/tema.css?v={nueva}"' in html
    assert "--color-marca: #980046;" in admin.get(f"/tema.css?v={nueva}").content.decode()


# --- Guardar


def test_guardar_valores_de_valladolid(admin):
    r = admin.post("/admin/apariencia/", valladolid(), follow=True)
    html = r.content.decode()
    assert "Apariencia guardada" in html and "contraste" not in html.split("<h1>")[0]
    a = Apariencia.actual()
    assert (a.color_marca, a.fuente) == ("#980046", FUENTE_VALLADOLID)
    assert (
        "<title>Apariencia – Comprobación de solicitudes – Ayuntamiento de Valladolid</title>"
        in html
    )
    assert Evento.objects.filter(accion="configurar apariencia").exists()


def test_contraste_insuficiente_avisa_pero_guarda(admin):
    r = admin.post("/admin/apariencia/", datos(color_marca="#FFCC00"), follow=True)
    html = r.content.decode()
    assert Apariencia.actual().color_marca == "#ffcc00"  # se normaliza a minúsculas
    assert "Se ha guardado, pero 2 combinaciones no alcanzan el contraste" in html
    assert "Cabecera y botón principal (blanco sobre marca) (1,51:1)" in html
    assert 'role="status"><strong>Atención:</strong>' in html
    assert '<strong class="errorlist">Insuficiente</strong>' in html


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("color_marca", "red"),
        ("color_marca", "#12345"),
        ("color_marca", "#123456; } body { display: none"),
        ("fuente", "Arial; } body { display: none } :root {"),
        ("fuente", "Arial</style>"),
        ("fuente", "Arial\\66"),
        ("url_ayuda", "javascript:alert(1)"),
        ("url_accesibilidad", "ftp://x.test/"),
    ],
)
def test_valores_no_validos(admin, campo, valor):
    antes = Apariencia.actual().css()
    r = admin.post("/admin/apariencia/", datos(**{campo: valor}))
    assert "errorlist" in r.content.decode()
    assert not Apariencia.objects.exists() and Apariencia.actual().css() == antes


def test_textos_de_cabecera_pie_y_acceso(admin, client):
    admin.post(
        "/admin/apariencia/",
        datos(
            nombre_aplicacion="Revisión de expedientes",
            url_ayuda="https://intranet.test/ayuda",
            unidad_responsable="Servicio de Informática",
            url_accesibilidad="https://intranet.test/accesibilidad",
            soporte="extensión 1234",
            aviso_acceso="Solo para fines municipales.",
        ),
    )
    html = admin.get("/").content.decode()
    assert "<title>Solicitudes – Revisión de expedientes</title>" in html
    assert '<a href="https://intranet.test/ayuda">Ayuda</a>' in html
    pie = html.split('<footer class="pie">')[1]
    assert "Servicio de Informática" in pie and "Soporte: extensión 1234" in pie
    assert '<a href="https://intranet.test/accesibilidad">Declaración de accesibilidad</a>' in pie
    client.logout()
    html = client.get("/entrar/").content.decode()
    assert "Solo para fines municipales." in html


def test_restablecer(admin):
    admin.post("/admin/apariencia/", valladolid() | {"logo_nuevo": subir("a.svg", SVG)})
    assert admin.get("/admin/apariencia/restablecer/").status_code == 200
    admin.post("/admin/apariencia/restablecer/")
    a = Apariencia.actual()
    assert (a.color_marca, a.logo, a.organizacion) == ("#1f3a5f", "", "Ayuntamiento de Valladolid")
    assert Evento.objects.filter(accion="restablecer apariencia").exists()


# --- Logo y favicon


def test_subir_y_servir_el_logo(admin, client):
    admin.post("/admin/apariencia/", valladolid() | {"logo_nuevo": subir("escudo.svg", SVG)})
    a = Apariencia.actual()
    assert re.fullmatch(r"[0-9a-f]{64}\.svg", a.logo)
    assert (imagenes.carpeta() / a.logo).read_bytes() == SVG
    html = admin.get("/").content.decode()
    assert f'<img src="/tema/{a.logo}" alt="Ayuntamiento de Valladolid" height="40">' in html
    client.logout()
    r = client.get(f"/tema/{a.logo}")  # también sin sesión, para la pantalla de acceso
    assert r.status_code == 200 and r["Content-Type"] == "image/svg+xml"
    assert b"".join(r.streaming_content) == SVG
    assert (
        "sandbox" in r["Content-Security-Policy"]
        and "default-src 'none'" in r["Content-Security-Policy"]
    )
    assert r["X-Content-Type-Options"] == "nosniff"
    assert r["Cache-Control"] == "public, max-age=31536000, immutable"


def test_favicon_y_quitar_imagenes(admin):
    admin.post("/admin/apariencia/", datos(favicon_nuevo=subir("i.png", PNG)))
    a = Apariencia.actual()
    assert a.favicon.endswith(".png")
    assert f'<link rel="icon" href="/tema/{a.favicon}">' in admin.get("/").content.decode()
    admin.post("/admin/apariencia/", datos(quitar_favicon="on"))
    assert Apariencia.actual().favicon == ""
    assert 'rel="icon"' not in admin.get("/").content.decode()


def test_solo_se_sirven_las_imagenes_en_uso(admin, client):
    admin.post("/admin/apariencia/", datos(logo_nuevo=subir("a.png", PNG)))
    viejo = Apariencia.actual().logo
    admin.post("/admin/apariencia/", datos(logo_nuevo=subir("b.svg", SVG)))
    assert client.get(f"/tema/{viejo}").status_code == 404
    for nombre in ("../../config/settings.py", "x.png", "a" * 64 + ".svg"):
        assert client.get(f"/tema/{nombre}").status_code == 404


@pytest.mark.parametrize(
    ("contenido", "mensaje"),
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "«script»"),
        (b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', "código"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"/></svg>',
         "enlazar"),
        (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink">'
         b'<use x:href="http://malo.test/a.svg#b"/></svg>', "enlazar"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>', "«foreignobject»"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(http://x)</style></svg>',
         "externos"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(http://x)"/></svg>',
         "externos"),
        (b'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "b">]><svg/>', "no se puede leer"),
        (b"<svg", "no se puede leer"),
        (b"<?xml version='1.0'?><html/>", "No es un SVG"),
        (b"GIF89a", "SVG, PNG o WebP"),
        (b"%PDF-1.4", "SVG, PNG o WebP"),
    ],
)  # fmt: skip
def test_imagenes_no_validas(admin, contenido, mensaje):
    r = admin.post("/admin/apariencia/", datos(logo_nuevo=subir("logo.svg", contenido)))
    html = r.content.decode()
    assert mensaje in html, html[html.find("errorlist") - 200 : html.find("errorlist") + 300]
    assert not Apariencia.objects.exists()


def test_imagen_demasiado_grande(admin):
    r = admin.post("/admin/apariencia/", datos(logo_nuevo=subir("a.png", PNG + b"\0" * 600_000)))
    assert "supera el máximo de 512 KB" in r.content.decode()


def test_webp(admin):
    webp = b"RIFF\x24\0\0\0WEBPVP8 " + b"\0" * 32
    admin.post("/admin/apariencia/", datos(logo_nuevo=subir("a.webp", webp)))
    assert Apariencia.actual().logo.endswith(".webp")


def test_la_pagina_muestra_contrastes_y_vista_previa(admin):
    html = admin.get("/admin/apariencia/").content.decode()
    assert html.count("<td>Cumple</td>") == 18
    assert 'id="vista-previa"' in html and "apariencia.js" in html
    assert "<legend>Marca</legend>" in html and 'data-token="color-marca"' in html


def test_sin_tabla_se_usa_la_apariencia_por_defecto(client, monkeypatch, caplog):
    from django.db import ProgrammingError

    def falla(cls):
        raise ProgrammingError('relation "apariencia_apariencia" does not exist')

    monkeypatch.setattr(Apariencia, "actual", classmethod(falla))
    r = client.get("/entrar/")
    assert r.status_code == 200 and "Comprobación de solicitudes" in r.content.decode()
    assert "--color-marca: #1f3a5f;" in client.get("/tema.css").content.decode()
    assert "se usa la de por defecto" in caplog.text
