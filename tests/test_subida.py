import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from configuracion.models import LimitesSubida, TipoExpediente
from solicitudes.models import Envio, Fichero, Pagina, Solicitud

from .test_ingesta import hacer_zip

pytestmark = pytest.mark.django_db


def fichero(nombre="2026-001234-000001.zip", contenido=None):
    datos = hacer_zip().getvalue() if contenido is None else contenido
    return SimpleUploadedFile(nombre, datos, "application/zip")


def subir(client, *ficheros, **opciones):
    return client.post("/subir/", {"ficheros": list(ficheros)}, follow=True, **opciones)


def test_subir_varios_con_resultado_por_fichero(gestor, tipo):
    r = subir(
        gestor,
        fichero(),
        fichero("2026-001234-000002_x.zip"),
        fichero("malo.zip"),
        fichero("2026-001234-000003.zip", b"no"),
        fichero("2026-001234-000004.zip", b""),
    ).content.decode()
    assert "2026-001234-000001: recibido (aportación 1)" in r
    assert "2026-001234-000002: recibido" in r
    assert "malo.zip: El nombre del fichero debe empezar" in r
    assert "2026-001234-000003.zip: El fichero no es un ZIP" in r
    assert "2026-001234-000004.zip: El fichero no es un ZIP" in r
    assert Solicitud.objects.count() == 2
    assert Envio.objects.first().usuario.username == "gestor"


def test_subir_sin_fichero(gestor):
    assert "errorlist" in gestor.post("/subir/").content.decode()


def test_fichero_grande_no_impide_los_demas(gestor, tipo, monkeypatch):
    LimitesSubida(pk=1, max_zip_mb=1).save()
    grande = fichero("2026-001234-000009.zip", b"x" * 1_500_000)
    r = subir(gestor, grande, fichero()).content.decode()
    assert "2026-001234-000009.zip supera el máximo de" in r
    assert "2026-001234-000001: recibido" in r
    grande.seek(0)
    r = subir(gestor, grande).content.decode()
    assert "supera el máximo de" in r


def test_un_fichero_grande_no_estropea_los_anteriores(gestor, tipo):
    LimitesSubida(pk=1, max_zip_mb=1).save()
    grande = fichero("2026-001234-000009.zip", b"x" * 1_500_000)
    r = subir(gestor, fichero(), grande, fichero("2026-001234-000002.zip")).content.decode()
    assert r.count("recibido (aportación 1)") == 2 and "supera el máximo de" in r


@pytest.mark.parametrize(("rol", "escribe"), [(None, False), ("", False), ("gestor", True)])
def test_sin_acceso_no_se_escribe_en_disco(crear_usuario, monkeypatch, rol, escribe):
    from django.core.files import uploadhandler

    creados = []
    original = uploadhandler.TemporaryUploadedFile

    def registrar(*args):
        creados.append(args)
        return original(*args)

    monkeypatch.setattr(uploadhandler, "TemporaryUploadedFile", registrar)
    # El control CSRF lee el cuerpo antes de comprobar la sesión y el rol.
    client = Client(enforce_csrf_checks=True)
    if rol is not None:
        u = crear_usuario("u", rol, guid_ad=uuid.uuid4())
        client.force_login(u, "cuentas.backends.ADBackend")
    client.cookies["csrftoken"] = "a" * 32
    r = client.post("/subir/", {"ficheros": [fichero()], "csrfmiddlewaretoken": "a" * 32})
    assert r.status_code == (302 if rol is None or escribe else 403)
    assert bool(creados) is escribe


def test_detalle_y_versiones(gestor, tipo, crear_usuario):
    subir(gestor, fichero())
    subir(gestor, fichero())
    ruta = "/solicitudes/2026-001234-000001/"
    assert "como quedó" not in gestor.get(ruta).content.decode()
    assert "como quedó tras la aportación 1" in gestor.get(ruta + "?version=1").content.decode()
    assert gestor.get(ruta + "?version=3").status_code == 404
    for raro in ("x", "-1", "٣", "9" * 30):
        assert gestor.get(ruta, {"version": raro}).status_code in (200, 404)
    assert gestor.get("/solicitudes/2026-001234-999999/").status_code == 404


def test_filtros_y_paginacion(gestor, tipo):
    TipoExpediente.objects.create(codigo="000002", nombre="Otro tipo")
    for i in range(55):
        Solicitud.objects.create(numero=f"2026-001234-{i:06}")
    Solicitud.objects.create(numero="2025-000002-000001", estado="error")
    r = gestor.get("/")
    assert len(r.context["listado"]) == 25
    assert len(gestor.get("/", {"pagina": 3}).context["listado"]) == 6
    for filtro in ({"numero": "2025-"}, {"tipo": "000002"}, {"estado": "error"}):
        assert [s.numero for s in gestor.get("/", filtro).context["listado"]] == [
            "2025-000002-000001"
        ]
    assert gestor.get("/", {"pagina": "x", "estado": "raro"}).status_code == 200


def test_texto_escapado(gestor, crear_fichero):
    f = crear_fichero(estado="procesado", ruta_original="<b>.pdf")
    Pagina.objects.create(
        fichero=f, numero=1, origen="mixto", texto_nativo="<script>", texto_ocr="leído"
    )
    r = gestor.get(f"/ficheros/{f.pk}/texto/").content.decode()
    assert "&lt;script&gt;" in r and "leído" in r and "<script>" not in r and "<b>.pdf" not in r


@pytest.mark.parametrize("estado", ["pendiente", "procesando", "procesado", "no_procesado"])
def test_solo_se_reintenta_lo_que_fallo(gestor, crear_fichero, estado):
    f = crear_fichero(estado=estado)
    r = gestor.post(f"/ficheros/{f.pk}/reintentar/", follow=True)
    assert "Solo se pueden reintentar" in r.content.decode()
    f.refresh_from_db()
    assert f.estado == estado


def test_no_se_reintenta_un_fichero_sin_contenido(gestor, crear_fichero):
    f = crear_fichero(estado="error", archivo="", sha256="")
    assert (
        "Solo se pueden reintentar"
        in gestor.post(f"/ficheros/{f.pk}/reintentar/", follow=True).content.decode()
    )
    assert Fichero.objects.get().estado == "error"


def test_no_se_ve_lo_que_no_es_visible(gestor, crear_fichero, monkeypatch):
    f = crear_fichero(estado="error")
    from solicitudes.models import SolicitudQuerySet

    monkeypatch.setattr(SolicitudQuerySet, "visibles_para", lambda self, u: self.none())
    assert "2026-001234" not in gestor.get("/").content.decode().replace("001234 —", "")
    assert gestor.get("/solicitudes/2026-001234-000001/").status_code == 404
    assert gestor.get(f"/ficheros/{f.pk}/texto/").status_code == 404
    assert gestor.post(f"/ficheros/{f.pk}/reintentar/").status_code == 404


def test_ficheros_ordenados_por_ruta(gestor, crear_fichero):
    f = crear_fichero(ruta_original="b.pdf")
    for ruta in ("c.pdf", "a.pdf"):
        Fichero.objects.create(envio=f.envio, ruta_original=ruta, archivo="a", sha256="a" * 64)
    r = gestor.get("/solicitudes/2026-001234-000001/")
    assert [x.ruta_original for x in r.context["ficheros"]] == ["a.pdf", "b.pdf", "c.pdf"]


def test_errores_de_ingesta_explican_como_resolverlo(gestor, tipo):
    r = subir(gestor, fichero("documentacion.zip"), fichero(contenido=b"no")).content.decode()
    assert "documentacion.zip: El nombre del fichero debe empezar por el número de expediente" in r
    assert "Cámbiale el nombre y súbelo de nuevo." in r
    assert "está dañado. Vuelve a crearlo y súbelo de nuevo." in r
    detalle = "/solicitudes/2026-001234-000001/"
    subir(gestor, fichero())
    r = gestor.post(
        detalle + "aportar/",
        {"ficheros": [SimpleUploadedFile("hoja.xlsx", b"PK\x03\x04x")]},
        follow=True,
    ).content.decode()
    assert "hoja.xlsx: este tipo de fichero no se admite. Envía PDF" in r
