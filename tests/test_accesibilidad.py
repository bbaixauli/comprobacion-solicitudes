"""Accesibilidad con axe-core en el navegador (manual de estilos, §5.4 y §8.6)."""

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import expect

from .test_estructura import paginas  # noqa: F401 (fixture)
from .test_navegador import pagina  # noqa: F401 (fixture)

pytestmark = [pytest.mark.navegador, pytest.mark.django_db(transaction=True)]
GRAVES = {"serious", "critical"}


def incidencias(navegador):
    resultado = Axe().run(navegador)
    graves = [v for v in resultado.response["violations"] if v["impact"] in GRAVES]
    return [
        f"{v['id']} ({v['impact']}): {v['help']} → "
        + "; ".join(n["html"][:120] for n in v["nodes"][:3])
        for v in graves
    ]


def test_axe_sin_incidencias_graves(pagina, paginas):  # noqa: F811
    problemas = {}
    for ruta in paginas:
        pagina.goto(ruta)
        if encontradas := incidencias(pagina):
            problemas[ruta] = encontradas
    # Un formulario con errores.
    pagina.goto("/admin/documentos/nuevo/")
    pagina.fill("[name=nombre]", "otro")  # reservado: lo rechaza el servidor, no el navegador
    pagina.click("button:text-is('Guardar')")
    pagina.wait_for_selector("[aria-invalid=true]")
    if encontradas := incidencias(pagina):
        problemas["formulario con errores"] = encontradas
    assert problemas == {}


def test_axe_en_la_pantalla_de_acceso(pagina, live_server):  # noqa: F811
    pagina.context.clear_cookies()
    pagina.goto("/entrar/")
    assert incidencias(pagina) == []


def test_sin_desplazamiento_horizontal_a_320_px(pagina, paginas):  # noqa: F811
    pagina.set_viewport_size({"width": 320, "height": 640})
    anchas = []
    for ruta in paginas:
        pagina.goto(ruta)
        # Las tablas se desplazan dentro de su contenedor; la página no.
        if pagina.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
            anchas.append(ruta)
    assert anchas == []


def test_saltar_al_contenido_con_el_teclado(pagina):  # noqa: F811
    pagina.goto("/")
    pagina.keyboard.press("Tab")
    enlace = pagina.locator(":focus")
    assert enlace.inner_text() == "Saltar al contenido principal"
    assert enlace.bounding_box()["y"] >= 0  # visible al recibir el foco
    pagina.keyboard.press("Enter")
    assert pagina.evaluate("document.activeElement.id") == "contenido"


def test_la_actualizacion_automatica_se_puede_pausar(pagina, crear_fichero):  # noqa: F811
    from solicitudes import informes
    from solicitudes.models import Informe

    f = crear_fichero(estado="procesado")
    i = Informe.objects.create(
        solicitud=f.envio.solicitud, envio=f.envio, version=1, usuario=f.envio.usuario,
        datos=informes.instantanea(f.envio),
    )  # fmt: skip
    assert i.en_curso
    pagina.goto(f"/informes/{i.pk}/")
    pagina.click("text=Pausar la actualización")
    assert pagina.get_attribute("[data-pausar]", "aria-pressed") == "true"
    pagina.evaluate("window.sinRecargar = true")
    pagina.wait_for_timeout(6000)  # más que el intervalo de 5 segundos
    assert pagina.evaluate("window.sinRecargar === true")
    pagina.reload()  # la pausa se recuerda en la sesión
    assert pagina.inner_text("[data-pausar]") == "Reanudar la actualización"


def test_axe_con_la_paleta_de_valladolid(pagina, paginas):  # noqa: F811
    from apariencia.models import Apariencia
    from apariencia.tokens import FUENTE_VALLADOLID, TOKENS

    a = Apariencia(pk=1, fuente=FUENTE_VALLADOLID, organizacion="Ayuntamiento de Valladolid")
    for t in TOKENS:
        setattr(a, t.campo, t.valladolid)
    a.save()
    problemas = {}
    for ruta in paginas[:8] + ["/admin/apariencia/"]:
        pagina.goto(ruta)
        assert (
            pagina.evaluate("getComputedStyle(document.querySelector('.cabecera')).backgroundColor")
            == "rgb(152, 0, 70)"
        )
        if encontradas := incidencias(pagina):
            problemas[ruta] = encontradas
    assert problemas == {}


def test_vista_previa_de_la_apariencia(pagina):  # noqa: F811
    pagina.goto("/admin/apariencia/")
    fondo = "getComputedStyle(document.querySelector('#vista-previa .cabecera')).backgroundColor"
    assert pagina.evaluate(fondo) == "rgb(31, 58, 95)"
    pagina.fill("[name=color_marca]", "#980046")
    assert pagina.evaluate(fondo) == "rgb(152, 0, 70)"
    # La página no cambia hasta guardar; el selector de color sigue al campo.
    assert (
        pagina.evaluate(
            "getComputedStyle(document.querySelector('header.cabecera')).backgroundColor"
        )
        == "rgb(31, 58, 95)"
    )
    assert pagina.input_value("[name=color_marca] + .selector-color") == "#980046"
    pagina.click("button:text-is('Guardar apariencia')")
    pagina.wait_for_selector("text=Apariencia guardada")
    # La hoja del tema puede llegar después del texto: expect reintenta.
    expect(pagina.locator("header.cabecera")).to_have_css("background-color", "rgb(152, 0, 70)")
