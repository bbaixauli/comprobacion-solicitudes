import uuid
from datetime import timedelta

import pytest
from django.db import DatabaseError
from django.urls import get_resolver
from django.utils import timezone

from auditoria import registro
from auditoria.acciones import ACCIONES, SIN_REGISTRO
from auditoria.models import Evento
from auditoria.red import ip_cliente
from solicitudes.ingesta import ingestar_zip
from solicitudes.models import Documento, Fichero, Pagina

from .test_ingesta import NOMBRE, hacer_zip

pytestmark = pytest.mark.django_db
RUTA = "/solicitudes/2026-001234-000001/"
CLAVE = "clave-local-larga"


def acciones(**filtro):
    return list(Evento.objects.filter(**filtro).order_by("pk").values_list("accion", flat=True))


def nombres(patrones):
    for p in patrones:
        if hasattr(p, "url_patterns"):
            yield from nombres(p.url_patterns)
        else:
            yield p.name


def test_toda_url_esta_declarada():
    todas = set(nombres(get_resolver().url_patterns))
    assert todas == set(ACCIONES) | SIN_REGISTRO
    assert not set(ACCIONES) & SIN_REGISTRO


@pytest.fixture
def documento(crear_fichero):
    f = crear_fichero(estado="procesado", ruta_original="DNI de María Ñúñez.pdf")
    Pagina.objects.create(fichero=f, numero=1, origen="nativo", texto_nativo="NIF 12345678Z")
    return Documento.objects.create(fichero=f, estado="analizado")


def test_consultas_y_cambios(documento, gestor):
    Evento.objects.all().delete()
    gestor.get(RUTA)
    gestor.get(f"/documentos/{documento.pk}/")
    gestor.get(f"/ficheros/{documento.fichero_id}/texto/")
    gestor.post(f"/documentos/{documento.pk}/analizar/")
    assert acciones() == ["ver solicitud", "ver documento", "ver texto", "analizar documento"]
    for e in Evento.objects.all():
        assert (e.nombre, e.ip, e.expediente) == ("gestor", "127.0.0.1", "2026-001234-000001")
    assert Evento.objects.first().objeto == f"analizar/{documento.pk}"


def test_descarga(gestor, crear_fichero, datos):
    datos.mkdir(exist_ok=True)
    (datos / "a").write_bytes(b"%PDF-")
    f = crear_fichero(estado="procesado", formato="pdf")
    gestor.get(f"/ficheros/{f.pk}/pdf/")
    assert "descargar original" in acciones()


def test_no_hay_datos_personales_de_los_documentos(documento, gestor):
    gestor.get(f"/documentos/{documento.pk}/")
    gestor.get(f"/ficheros/{documento.fichero_id}/texto/")
    gestor.post(f"/documentos/{documento.pk}/campos/", {"version": "", "campo-nif": "99999999R"})
    volcado = str(list(Evento.objects.values()))
    for dato in ("María", "DNI", "12345678Z", "99999999R"):
        assert dato not in volcado


def test_las_repeticiones_se_registran_una_vez(documento, gestor):
    Evento.objects.all().delete()
    for _ in range(3):
        gestor.get(RUTA)
    assert acciones() == ["ver solicitud"]
    Evento.objects.update(fecha=timezone.now() - timedelta(minutes=11))
    gestor.get(RUTA)
    assert acciones() == ["ver solicitud"] * 2


def test_los_cambios_se_registran_siempre(documento, gestor):
    for _ in range(2):
        Documento.objects.update(estado="analizado")
        gestor.post(f"/documentos/{documento.pk}/analizar/")
    assert acciones().count("analizar documento") == 2


def test_no_se_mezclan_usuarios_ni_objetos(documento, gestor, crear_usuario, client):
    Documento.objects.update(pagina_inicio=1, pagina_fin=1)
    otro = Documento.objects.create(
        fichero=documento.fichero, estado="analizado", pagina_inicio=2, pagina_fin=2
    )
    Evento.objects.all().delete()
    gestor.get(f"/documentos/{documento.pk}/")
    gestor.get(f"/documentos/{otro.pk}/")
    client.force_login(crear_usuario("b", "gestor"), "cuentas.backends.LocalBackend")
    Evento.objects.filter(accion="entrar").delete()
    client.get(f"/documentos/{documento.pk}/")
    assert len(acciones()) == 3


def test_acceso_denegado(documento, gestor):
    gestor.get("/admin/llm/")
    e = Evento.objects.first()
    assert (e.accion, e.detalle, e.nombre) == ("acceso denegado", "config_llm", "gestor")


def test_lo_inexistente_y_lo_anonimo_no_se_registra(client, gestor):
    Evento.objects.all().delete()
    gestor.get("/documentos/999/")
    gestor.get("/no-existe/")
    assert acciones() == []
    gestor.logout()
    Evento.objects.all().delete()
    client.get(RUTA)
    assert acciones() == []


def test_si_no_se_puede_registrar_no_se_sirve(documento, gestor, monkeypatch):
    def fallar(*a, **k):
        raise DatabaseError

    monkeypatch.setattr("auditoria.middleware.registrar", fallar)
    with pytest.raises(DatabaseError):
        gestor.get(f"/ficheros/{documento.fichero_id}/texto/")


def test_administracion(admin, tipo):
    admin.post("/admin/limites/", {})
    admin.get(f"/admin/expedientes/{tipo.pk}/")
    assert acciones()[-1] == "configurar límites"


def test_aportacion_por_cualquier_via(tipo, crear_usuario):
    u = crear_usuario("ana", "gestor")
    ingestar_zip(hacer_zip(), NOMBRE, u)
    ingestar_zip(hacer_zip(), NOMBRE, u, sustituye=True)
    e = Evento.objects.order_by("pk")
    assert [(x.accion, x.expediente, x.objeto, x.detalle, x.nombre) for x in e] == [
        ("aportar documentación", "2026-001234-000001", "aportacion/1", "añade", "ana"),
        ("aportar documentación", "2026-001234-000001", "aportacion/2", "sustituye", "ana"),
    ]


def test_acceso_y_salida(client, crear_usuario):
    crear_usuario("ana", "gestor")
    client.post("/entrar/", {"username": "ana", "password": CLAVE})
    client.post("/salir/")
    assert acciones(nombre="ana") == ["entrar", "salir"]


@pytest.mark.parametrize("escrito", ["mi-contraseña-secreta", "a\tb", "x" * 150])
def test_un_acceso_fallido_no_guarda_lo_escrito(client, escrito):
    client.post("/entrar/", {"username": escrito, "password": "otra-secreta"})
    e = Evento.objects.get()
    assert (e.accion, e.nombre, e.ip) == ("acceso fallido", "", "127.0.0.1")
    assert "secreta" not in str(list(Evento.objects.values()))


def test_acceso_fallido_de_un_usuario_conocido(client, crear_usuario):
    crear_usuario("ana", "gestor")
    client.post("/entrar/", {"username": "ANA@pruebas.test", "password": "mal"})
    assert Evento.objects.get().nombre == "ana"


def test_el_registro_sobrevive_al_usuario(crear_usuario):
    u = crear_usuario("ana", "gestor", guid_ad=uuid.uuid4())
    registro.registrar("x", u)
    u.delete()
    e = Evento.objects.get()
    assert (e.usuario, e.nombre) == (None, "ana")


def test_un_evento_no_se_modifica(crear_usuario):
    e = registro.registrar("x", crear_usuario("ana"))
    e.accion = "y"
    with pytest.raises(TypeError):
        e.save()


def test_pantalla_y_filtros(admin, crear_usuario):
    Evento.objects.all().delete()
    u = crear_usuario("ana", "gestor")
    registro.registrar("ver solicitud", u, expediente="2026-001234-000001")
    registro.registrar("<script>alert(1)", u)
    Evento.objects.filter(accion="ver solicitud").update(fecha=timezone.now() - timedelta(days=5))
    r = admin.get("/admin/auditoria/")
    assert "<script>alert" not in r.content.decode()
    assert "consultar auditoría" in acciones()
    ayer = (timezone.localdate() - timedelta(days=1)).isoformat()
    for filtro in (
        {"expediente": "001234"}, {"accion": "VER SOL"}, {"hasta": ayer, "usuario": "AN"}
    ):  # fmt: skip
        pagina = admin.get("/admin/auditoria/", filtro).context["listado"]
        assert [e.accion for e in pagina] == ["ver solicitud"]
    assert admin.get("/admin/auditoria/", {"desde": "x", "pagina": "x"}).status_code == 200


# --- IP del cliente


@pytest.mark.parametrize(
    ("proxies", "reenviada", "esperada"),
    [
        (0, "6.6.6.6", "10.0.0.1"),  # sin proxies declarados no se cree a nadie
        (1, "6.6.6.6, 1.2.3.4", "1.2.3.4"),
        (2, "6.6.6.6, 1.2.3.4, 10.0.0.9", "1.2.3.4"),
        (1, "", "10.0.0.1"), (2, "1.2.3.4", "10.0.0.1"), (1, "2001:db8::1", "2001:db8::1"),
        (1, "no-es-ip", None),
    ],
)  # fmt: skip
def test_ip(rf, settings, proxies, reenviada, esperada):
    settings.NUM_PROXIES = proxies
    cabeceras = {"HTTP_X_FORWARDED_FOR": reenviada} if reenviada else {}
    assert ip_cliente(rf.get("/", REMOTE_ADDR="10.0.0.1", **cabeceras)) == esperada


def test_ver_fichero_ajeno_no_revela_expediente(gestor, documento):
    Fichero.objects.get()
    gestor.get("/admin/documentos/1/")
    assert Evento.objects.first().expediente == ""
