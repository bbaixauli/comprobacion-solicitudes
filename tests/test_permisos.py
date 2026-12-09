import pytest
from django.urls import get_resolver

from configuracion.models import TipoDocumento, TipoExpediente
from solicitudes import informes
from solicitudes.models import Documento, Informe

pytestmark = pytest.mark.django_db
A_ENTRAR = "/entrar/?next="

# Toda URL debe figurar aquí. Código esperado con GET: anónimo, sin rol, gestor y admin.
MATRIZ = {
    "": (302, 403, 200, 200),
    "subir/": (302, 403, 200, 200),
    "solicitudes/<str:numero>/": (302, 403, 200, 200),
    "ficheros/<int:pk>/texto/": (302, 403, 200, 200),
    "ficheros/<int:pk>/reintentar/": (302, 403, 405, 405),
    # 404: el fichero de la prueba no existe en disco o no tiene páginas.
    "ficheros/<int:pk>/separar/": (302, 403, 200, 200),
    "ficheros/<int:pk>/pdf/": (302, 403, 404, 404),
    "ficheros/<int:pk>/paginas/<int:numero>/": (302, 403, 404, 404),
    "solicitudes/<str:numero>/analizar/": (302, 403, 405, 405),
    "solicitudes/<str:numero>/aportar/": (302, 403, 405, 405),
    "documentos/<int:pk>/reemplazar/": (302, 403, 405, 405),
    "solicitudes/<str:numero>/informes/": (302, 403, 405, 405),
    "informes/<int:pk>/": (302, 403, 200, 200),
    "informes/<int:pk>/reintentar/": (302, 403, 405, 405),
    "documentos/<int:pk>/": (302, 403, 200, 200),
    "documentos/<int:pk>/tipo/": (302, 403, 405, 405),
    "documentos/<int:pk>/campos/": (302, 403, 405, 405),
    "documentos/<int:pk>/analizar/": (302, 403, 405, 405),
    "documentos/<int:pk>/validar-firmas/": (302, 403, 405, 405),
    "entrar/": (200, 302, 302, 302),
    "salir/": (405, 405, 405, 405),
    "admin/": (302, 403, 403, 200),
    "admin/ldap/": (302, 403, 403, 200),
    "admin/expedientes/": (302, 403, 403, 200),
    "admin/expedientes/nuevo/": (302, 403, 403, 200),
    "admin/expedientes/borrar/": (302, 403, 403, 302),  # sin selección, vuelve al listado
    "admin/expedientes/<int:pk>/": (302, 403, 403, 200),
    "admin/expedientes/<int:pk>/clonar/": (302, 403, 403, 200),
    "admin/expedientes/<int:pk>/borrar/": (302, 403, 403, 200),
    "admin/documentos/": (302, 403, 403, 200),
    "admin/documentos/nuevo/": (302, 403, 403, 200),
    "admin/documentos/borrar/": (302, 403, 403, 302),
    "admin/documentos/<int:pk>/": (302, 403, 403, 200),
    "admin/documentos/<int:pk>/borrar/": (302, 403, 403, 200),
    "admin/estado/": (302, 403, 403, 200),
    "admin/estado/recuperar/": (302, 403, 403, 405),
    "admin/conservacion/": (302, 403, 403, 200),
    "admin/retener/<str:numero>/": (302, 403, 403, 405),
    "api/v1/envios/": (403, 403, 403, 403),  # desactivada por defecto
    "api/v1/envios/<int:pk>/": (403, 403, 403, 403),
    "admin/tokens/": (302, 403, 403, 200),
    "admin/tokens/nuevo/": (302, 403, 403, 200),
    "admin/tokens/<int:pk>/revocar/": (302, 403, 403, 405),
    "admin/auditoria/": (302, 403, 403, 200),
    "admin/excel/exportar/": (302, 403, 403, 200),
    "admin/excel/plantilla/": (302, 403, 403, 200),
    "admin/excel/importar/": (302, 403, 403, 200),
    "admin/llm/": (302, 403, 403, 200),
    "admin/afirma/": (302, 403, 403, 200),
    "admin/limites/": (302, 403, 403, 200),
    "salud/": (200, 200, 200, 200),
    "tema.css": (200, 200, 200, 200),
    "tema/<str:archivo>": (404, 404, 404, 404),  # pública; no existe la imagen de la prueba
    "admin/apariencia/": (302, 403, 403, 200),
    "admin/apariencia/restablecer/": (302, 403, 403, 200),
}


def rutas(patrones, prefijo=""):
    for p in patrones:
        ruta = prefijo + str(p.pattern)
        if hasattr(p, "url_patterns"):
            yield from rutas(p.url_patterns, ruta)
        else:
            yield ruta


def test_todas_las_urls_estan_en_la_matriz():
    assert set(rutas(get_resolver().url_patterns)) == set(MATRIZ)


@pytest.mark.parametrize("ruta", MATRIZ)
@pytest.mark.parametrize(("indice", "rol"), enumerate([None, "", "gestor", "admin"]))
def test_matriz(client, crear_usuario, crear_fichero, ruta, indice, rol):
    if rol is not None:
        u = crear_usuario("u", rol or "gestor")
        client.force_login(u, "cuentas.backends.LocalBackend")
        if rol == "":  # usuario de AD que pierde el rol con la sesión abierta
            import uuid

            u.rol, u.guid_ad = "", uuid.uuid4()
            u.save()
            client.force_login(u, "cuentas.backends.ADBackend")
    fichero = crear_fichero(estado="no_procesado")
    pk = {
        "api/": 1,
        "tema/": 0,
        "admin/tokens/": 1,
        "admin/retener/": fichero.envio.solicitud.numero,
        "solicitudes/": fichero.envio.solicitud.numero,
        "ficheros/": fichero.pk,
        "informes/": Informe.objects.create(
            solicitud=fichero.envio.solicitud,
            envio=fichero.envio,
            version=1,
            usuario=fichero.envio.usuario,
            datos=informes.instantanea(fichero.envio),
        ).pk,
        "documentos/": Documento.objects.create(fichero=fichero).pk,
        "admin/expedientes/": TipoExpediente.objects.create(codigo="000001", nombre="x").pk,
        "admin/documentos/": TipoDocumento.objects.create(nombre="x").pk,
    }
    for prefijo, valor in pk.items():
        if ruta.startswith(prefijo):
            ruta_real = ruta.replace("<int:pk>", str(valor)).replace("<str:numero>", str(valor))
            ruta_real = ruta_real.replace("<int:numero>", "1")
            ruta_real = ruta_real.replace("<str:archivo>", "0" * 64 + ".png")
            break
    else:
        ruta_real = ruta
    assert "<" not in ruta_real
    r = client.get(f"/{ruta_real}")
    assert r.status_code == MATRIZ[ruta][indice]
    if rol is None and r.status_code == 302:
        assert r.url.startswith(A_ENTRAR)


@pytest.mark.parametrize("rol", ["gestor", None])
def test_post_a_configuracion_denegado(client, crear_usuario, rol):
    if rol:
        client.force_login(crear_usuario("u", rol), "cuentas.backends.LocalBackend")
    assert client.post("/admin/ldap/", {"probar": ""}).status_code == (403 if rol else 302)


def test_salir_cierra_la_sesion(client, crear_usuario):
    client.force_login(crear_usuario("u", "gestor"), "cuentas.backends.LocalBackend")
    client.post("/salir/")
    assert client.get("/").status_code == 302


def test_no_redirige_a_otro_sitio(client, crear_usuario):
    crear_usuario("u", "gestor")
    r = client.post(
        "/entrar/",
        {"username": "u", "password": "clave-local-larga", "next": "https://malo.test/"},
    )
    assert r.url == "/"


def test_csrf_obligatorio(crear_usuario):
    from django.test import Client

    c = Client(enforce_csrf_checks=True)
    c.force_login(crear_usuario("u", "admin"), "cuentas.backends.LocalBackend")
    assert c.post("/admin/ldap/", {}).status_code == 403


@pytest.mark.parametrize("ruta", [r for r in MATRIZ if r.startswith("admin/")])
def test_un_gestor_no_puede_enviar_datos_de_administracion(client, crear_usuario, ruta):
    tipo = TipoExpediente.objects.create(codigo="000001", nombre="x")
    client.force_login(crear_usuario("u", "gestor"), "cuentas.backends.LocalBackend")
    assert client.post("/" + ruta.replace("<int:pk>", str(tipo.pk))).status_code == 403
    assert TipoExpediente.objects.count() == 1
