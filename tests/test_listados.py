"""Paginación y ordenación de los listados (#39)."""

import re

import pytest
from django.test import RequestFactory

from config.listados import Columna, Listado
from configuracion.models import TipoDocumento
from solicitudes.models import Solicitud

COLUMNAS = [Columna("nombre", "Nombre", ("nombre",)), Columna("otra", "Otra")]


def listado(**parametros):
    request = RequestFactory().get("/", parametros)
    return Listado(request, TipoDocumento.objects.all(), COLUMNAS, "nombre")


@pytest.fixture
def documentos(db):
    TipoDocumento.objects.bulk_create(TipoDocumento(nombre=f"Doc {i:03}") for i in range(60))


def test_por_defecto_25(documentos):
    x = listado()
    assert (len(x), x.desde, x.hasta, x.total) == (25, 1, 25, 60)
    assert x.por_pagina == 25


@pytest.mark.parametrize(("pedido", "filas"), [("10", 10), ("100", 60), ("7", 25), ("x", 25)])
def test_tamanos_admitidos(documentos, pedido, filas):
    assert len(listado(por_pagina=pedido)) == filas


def test_ultima_pagina_y_pagina_no_valida(documentos):
    x = listado(pagina="3")
    assert (x.desde, x.hasta) == (51, 60)
    assert listado(pagina="x").pagina.number == 1
    assert listado(pagina="99").pagina.number == 3


def test_orden_y_sentido(documentos):
    assert [t.nombre for t in listado(por_pagina="10", orden="-nombre")][:2] == [
        "Doc 059",
        "Doc 058",
    ]
    asc = listado()
    cabecera = asc.columnas[0]
    assert cabecera.sentido == "ascending"
    assert "orden=-nombre" in cabecera.url and cabecera.accion == "descendente"
    desc = listado(orden="-nombre").columnas[0]
    assert desc.sentido == "descending" and "orden=nombre" in desc.url


@pytest.mark.parametrize("orden", ["otra", "-otra", "pk", "nombre;", "-"])
def test_solo_columnas_ordenables(documentos, orden):
    x = listado(orden=orden)
    assert x.orden == "nombre"
    assert not x.columnas[1].ordenable and x.columnas[1].sentido is None


def test_los_enlaces_conservan_filtros_y_vuelven_a_la_primera_pagina(documentos):
    x = listado(pagina="2", por_pagina="10", q="a&b")
    url = x.columnas[0].url
    assert not re.search(r"[?&]pagina=", url) and "por_pagina=10" in url and "q=a%26b" in url
    assert ("pagina", "2") not in x.para_tamano and ("q", "a&b") in x.para_tamano
    assert x.para_filtro == [("por_pagina", "10")]
    assert "pagina=3" in x.siguiente and "pagina=1" in x.anterior


def test_paginas_omitidas(documentos):
    TipoDocumento.objects.bulk_create(TipoDocumento(nombre=f"Más {i:03}") for i in range(40))
    x = listado(por_pagina="10", pagina="10")
    assert [n for n, _ in x.paginas] == [1, None, 8, 9, 10]
    assert [n for n, _ in listado(por_pagina="10", pagina="5").paginas] == [
        1, 2, 3, 4, 5, 6, 7, None, 10
    ]  # fmt: skip


def test_desempate_estable(tipo):
    # Con el mismo nombre de tipo, el orden lo fija la clave primaria.
    for i in range(30):
        Solicitud.objects.create(numero=f"2026-001234-{i:06}")
    vistos = []
    for pagina in (1, 2):
        request = RequestFactory().get("/", {"pagina": pagina, "orden": "estado"})
        columnas = [Columna("estado", "Estado", ("estado",))]
        vistos += [s.pk for s in Listado(request, Solicitud.objects.all(), columnas, "estado")]
    assert len(set(vistos)) == 30


# --- En las pantallas


def test_pantalla_solicitudes(gestor, tipo):
    for i in range(30):
        Solicitud.objects.create(numero=f"2026-001234-{i:06}", tipo=tipo)
    html = gestor.get("/", {"orden": "numero", "numero": "2026"}).content.decode()
    assert "Mostrando 1–25 de 30" in html
    assert re.search(r'<th scope="col" aria-sort="ascending"><a class="ordenar" href="[^"]*'
                     r'orden=-numero', html)  # fmt: skip
    # El filtro conserva el orden y no la página.
    assert '<input type="hidden" name="orden" value="numero">' in html
    assert 'aria-current="page"' in html
    assert '<option value="25" selected>' in html
    primera = gestor.get("/", {"orden": "-numero"}).context["listado"]
    assert next(iter(primera)).numero == "2026-001234-000029"


def test_sin_filas_no_hay_paginacion(gestor):
    html = gestor.get("/").content.decode()
    assert "Mostrando" not in html and "No hay solicitudes." in html


@pytest.mark.parametrize(
    ("ruta", "orden"),
    [
        ("/admin/auditoria/", "accion"),
        ("/admin/documentos/", "usos"),
        ("/admin/expedientes/", "documentos"),
        ("/admin/tokens/", "caduca"),
    ],
)
def test_pantallas_de_administracion(admin, ruta, orden):
    for o in (orden, f"-{orden}"):
        r = admin.get(ruta, {"orden": o, "por_pagina": "10"})
        assert r.status_code == 200
        assert r.context["listado"].orden == o
