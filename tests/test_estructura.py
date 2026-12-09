"""Estructura de página del manual de estilos (§4.1) en todas las pantallas."""

import re

import pytest
from django.conf import settings

from configuracion.models import TipoDocumento, TipoExpediente
from solicitudes import informes
from solicitudes.models import Documento, Informe

pytestmark = pytest.mark.django_db
APLICACION = "Comprobación de solicitudes"


@pytest.fixture
def paginas(crear_fichero):
    """Rutas de las pantallas principales, con datos para que no salgan vacías."""
    f = crear_fichero(estado="procesado")
    numero = f.envio.solicitud.numero
    d = Documento.objects.create(fichero=f, estado="analizado")
    i = Informe.objects.create(
        solicitud=f.envio.solicitud, envio=f.envio, version=1, usuario=f.envio.usuario,
        datos=informes.instantanea(f.envio),
    )  # fmt: skip
    e = TipoExpediente.objects.get()
    t = TipoDocumento.objects.create(nombre="DNI")
    return [
        "/", "/subir/", f"/solicitudes/{numero}/", f"/documentos/{d.pk}/", f"/informes/{i.pk}/",
        f"/ficheros/{f.pk}/texto/", "/admin/", "/admin/expedientes/", "/admin/expedientes/nuevo/",
        f"/admin/expedientes/{e.pk}/", f"/admin/expedientes/{e.pk}/clonar/",
        f"/admin/expedientes/{e.pk}/borrar/", f"/admin/expedientes/borrar/?id={e.pk}",
        "/admin/documentos/", f"/admin/documentos/{t.pk}/", "/admin/llm/", "/admin/limites/",
        "/admin/ldap/", "/admin/tokens/", "/admin/tokens/nuevo/", "/admin/auditoria/",
        "/admin/estado/", "/admin/conservacion/", "/admin/excel/importar/",
        "/admin/apariencia/", "/admin/apariencia/restablecer/",
    ]  # fmt: skip


def comprobar(html, ruta):
    # Lo que va en <template> no se muestra: es, por ejemplo, el informe para copiar.
    html = re.sub(r"<template.*?</template>", "", html, flags=re.S)
    titulo = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    pagina, _, aplicacion = titulo.rpartition(" – ")
    assert aplicacion == APLICACION and pagina.strip(), (ruta, titulo)
    assert len(re.findall(r"<h1[ >]", html)) == 1, ruta
    assert 'href="#contenido">Saltar al contenido principal</a>' in html, ruta
    assert '<main id="contenido"' in html and '<footer class="pie">' in html, ruta
    assert "<th>" not in html, ruta  # todas las cabeceras con scope
    assert html.count("<table") == html.count("<caption"), ruta
    assert 'style="' not in html, ruta


def test_todas_las_pantallas(admin, paginas):
    for ruta in paginas:
        r = admin.get(ruta)
        assert r.status_code == 200, ruta
        comprobar(r.content.decode(), ruta)


def test_pantalla_de_acceso(client):
    html = client.get("/entrar/").content.decode()
    comprobar(html, "/entrar/")
    assert "<title>Entrar – " in html and "La actividad queda registrada" in html
    assert 'class="navegacion"' not in html


def test_navegacion_marca_la_seccion_activa(admin):
    html = admin.get("/").content.decode()
    assert 'href="/" aria-current="page">Solicitudes' in html
    html = admin.get("/admin/").content.decode()
    assert 'href="/admin/" aria-current="page">Administración' in html
    html = admin.get("/admin/llm/").content.decode()
    assert 'href="/admin/" aria-current="true">Administración' in html
    assert 'aria-label="Migas de pan"' in html


def test_un_gestor_no_ve_la_administracion(gestor):
    html = gestor.get("/").content.decode()
    assert "Administración" not in html


def test_campos_obligatorios_y_resumen_de_errores(admin):
    html = admin.get("/admin/documentos/nuevo/").content.decode()
    assert 'for="id_nombre">Nombre <span class="obligatorio">(obligatorio)</span>' in html
    assert 'for="id_descripcion">Descripción</label>' in html
    html = admin.post("/admin/documentos/nuevo/", {"nombre": "", "filas-TOTAL_FORMS": 0,
                      "filas-INITIAL_FORMS": 0}).content.decode()  # fmt: skip
    resumen = html.split('<div class="aviso error" role="alert">')[1].split("</div>")[0]
    assert '<a href="#id_nombre">Nombre</a>' in resumen
    assert 'aria-invalid="true"' in html


def test_mensajes_con_texto_y_rol(admin):
    html = admin.post("/admin/limites/", {
        "max_zip_mb": 10, "max_descomprimido_mb": 50, "max_ficheros": 5, "max_paginas": 20
    }, follow=True).content.decode()  # fmt: skip
    assert (
        '<p class="aviso success" role="status"><strong>Hecho:</strong> Límites guardados' in html
    )
    html = admin.post("/admin/expedientes/borrar/", follow=True).content.decode()
    assert 'role="alert"><strong>Error:</strong> Marca al menos un tipo para borrarlo.' in html


# --- Textos (manual de estilos, §7; #41)

PLANTILLAS = sorted((settings.BASE_DIR / "plantillas").rglob("*.html"))
# Verbos sueltos que no dicen qué se hace: «Guardar tipo de documento», no «Guardar».
GENERICOS = {
    "guardar", "enviar", "aceptar", "crear", "borrar", "copiar", "subir", "importar",
    "aplicar", "restablecer", "clonar", "ok", "continuar", "ir", "nuevo", "nuevo tipo",
}  # fmt: skip
ACCION = re.compile(r"<(button|a)\b([^>]*)>(.*?)</\1>", re.S)
# Desdoblamientos con barra, paréntesis, arroba o «x»: se usan genéricos y colectivos.
NO_INCLUSIVO = re.compile(r"\b\w+[oe]s?/as?\b|\b\w+\((a|as|os)\)|\b\w+@s\b|\b\w+xs\b", re.I)
# Masculinos genéricos para personas en el texto visible.
MASCULINOS = re.compile(r"\b(gestor|gestores|administrador|administradores|usuarios?)\b", re.I)


def _texto(fragmento, variables=" "):
    """Texto visible: sin etiquetas ni código de plantilla; las variables, por `variables`."""
    sin_codigo = re.sub(r"{{.*?}}", variables, fragmento, flags=re.S)
    sin_codigo = re.sub(r"{%.*?%}|{#.*?#}", " ", sin_codigo, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", sin_codigo).split())


@pytest.mark.parametrize("ruta", PLANTILLAS, ids=lambda p: p.name)
def test_botones_y_enlaces_dicen_que_hacen(ruta):
    genericos = [
        texto
        for _, atributos, contenido in ACCION.findall(ruta.read_text())
        if "data-muestra" not in atributos
        and (texto := _texto(contenido, " … ")).casefold().strip("← →") in GENERICOS
    ]
    assert genericos == []


@pytest.mark.parametrize(
    "ruta", [*PLANTILLAS, settings.BASE_DIR / "docs" / "uso.md"], ids=lambda p: p.name
)
def test_lenguaje_inclusivo(ruta):
    texto = ruta.read_text()
    if ruta.suffix == ".html":
        texto = _texto(texto)
    assert NO_INCLUSIVO.findall(texto) == []
    assert MASCULINOS.findall(texto) == []
