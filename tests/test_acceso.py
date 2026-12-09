import logging
import uuid
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection

from cuentas.backends import ADBackend
from cuentas.cifrado import ErrorCifrado
from cuentas.directorio import Directorio, DirectorioNoDisponible, Persona
from cuentas.models import ConfigLDAP, Usuario

from .conftest import CLAVE

pytestmark = pytest.mark.django_db
LOCAL = "clave-local-larga"
DN = "CN=x,DC=pruebas,DC=test"


def persona(nombre="ana", rol="gestor", guid=None):
    return Persona(guid or uuid.uuid4(), nombre, "Ana", "Prueba", "", rol)


def autenticar(p, nombre=None):
    with patch.object(Directorio, "autenticar", return_value=p):
        return ADBackend().authenticate(None, nombre or p.usuario, "x")


def entrar(client, usuario, clave=LOCAL):
    return client.post("/entrar/", {"username": usuario, "password": clave})


# --- Cuenta local y AD caído


def test_ad_caido_la_cuenta_de_emergencia_entra(client, crear_usuario, config_ldap):
    config_ldap.puerto = 1
    config_ldap.save()
    crear_usuario("emergencia", "admin")
    assert entrar(client, "emergencia").status_code == 302
    assert client.get("/admin/ldap/").status_code == 200


def test_ad_caido_se_avisa_al_usuario(client, config_ldap):
    config_ldap.puerto = 1
    config_ldap.save()
    r = entrar(client, "gestor")
    assert "no está disponible" in r.content.decode()


def test_ad_lento_agota_el_tiempo(config_ldap):
    import socket
    import time

    with socket.create_server(("127.0.0.1", 0)) as s:  # acepta y no responde
        config_ldap.puerto = s.getsockname()[1]
        config_ldap.tiempo_maximo = 1
        inicio = time.monotonic()
        with pytest.raises(DirectorioNoDisponible):
            Directorio(config_ldap).autenticar("gestor", CLAVE)
        assert time.monotonic() - inicio < 5


@pytest.mark.parametrize("activo", [True, False])
def test_ad_desactivado_o_sin_configurar_no_se_consulta(client, activo):
    if not activo:
        ConfigLDAP.objects.create(pk=1, activo=False, servidor="x", clave_cifrada="x")
    with patch.object(Directorio, "autenticar") as m:
        assert entrar(client, "gestor").status_code == 200
    m.assert_not_called()


def test_clave_local_incorrecta_no_consulta_ad(client, crear_usuario, config_ldap):
    crear_usuario("emergencia", "admin")
    with patch.object(Directorio, "autenticar") as m:
        entrar(client, "EMERGENCIA", "incorrecta")
    m.assert_not_called()


def test_usuario_de_ad_no_puede_tomar_una_cuenta_local(crear_usuario, config_ldap):
    cuenta = crear_usuario("emergencia", "admin")
    assert autenticar(persona("emergencia", "admin"), "emergencia@pruebas.test") is None
    cuenta.refresh_from_db()
    assert cuenta.es_local
    assert Usuario.objects.count() == 1


def test_usuario_de_ad_no_entra_con_contrasena_local(client, crear_usuario):
    u = crear_usuario("ana", "admin", guid_ad=uuid.uuid4())
    assert u.check_password(LOCAL)
    assert entrar(client, "ana").status_code == 200


def test_cuenta_local_inactiva_o_sin_rol(client, crear_usuario):
    crear_usuario("inactiva", "admin", is_active=False)
    crear_usuario("sinrol")
    assert entrar(client, "inactiva").status_code == 200
    assert entrar(client, "sinrol").status_code == 200


# --- Sincronización


def test_cambio_de_nombre_conserva_la_cuenta(config_ldap):
    guid = uuid.uuid4()
    uno = autenticar(persona("ana", guid=guid))
    dos = autenticar(persona("anamaria", guid=guid))
    assert uno.pk == dos.pk
    assert dos.username == "anamaria"


def test_nombre_reutilizado_no_hereda_la_cuenta(config_ldap):
    antigua = autenticar(persona("ana", "admin"))
    nueva = autenticar(persona("ana", "gestor"))
    antigua.refresh_from_db()
    assert antigua.pk != nueva.pk
    assert (nueva.username, nueva.rol) == ("ana", "gestor")
    assert antigua.rol == "" and antigua.username.startswith("ana#")


def test_el_rol_se_actualiza_en_cada_acceso(config_ldap):
    guid = uuid.uuid4()
    assert autenticar(persona(rol="admin", guid=guid)).es_admin
    assert not autenticar(persona(rol="gestor", guid=guid)).es_admin
    assert autenticar(persona(rol="", guid=guid)) is None
    assert Usuario.objects.get().rol == ""


def test_cuenta_desactivada_en_la_aplicacion_no_entra(config_ldap):
    p = persona()
    Usuario.objects.filter(pk=autenticar(p).pk).update(is_active=False)
    assert autenticar(p) is None


def test_desactivar_expulsa_la_sesion(client, crear_usuario):
    u = crear_usuario("ana", "gestor", guid_ad=uuid.uuid4())
    client.force_login(u, "cuentas.backends.ADBackend")
    assert client.get("/").status_code == 200
    Usuario.objects.update(is_active=False)
    assert client.get("/").status_code == 302


# --- Secretos


def formulario(**cambios):
    return {
        "activo": "on", "servidor": "127.0.0.1", "puerto": 1, "cifrado": "ldaps", "ca_pem": "",
        "base_dn": DN, "usuario_enlace": DN, "clave": "Secreta-Enlace", "grupo_gestores": DN,
        "grupo_admins": DN, "tiempo_maximo": 5, "guardar": "",
    } | cambios  # fmt: skip


def test_la_clave_no_queda_en_claro(admin, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    r = admin.post("/admin/ldap/", formulario(), follow=True)
    assert "Configuración guardada" in r.content.decode()
    assert "Secreta-Enlace" not in r.content.decode()
    for boton in ({"probar": ""}, {"servidor": "no válido"}):
        r = admin.post("/admin/ldap/", formulario(**boton))
        assert "Secreta-Enlace" not in r.content.decode()
    with connection.cursor() as c:
        c.execute("SELECT * FROM cuentas_configldap")
        assert "Secreta-Enlace" not in str(c.fetchall())
    assert ConfigLDAP.actual().clave == "Secreta-Enlace"
    assert "Secreta-Enlace" not in "".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("django.db")
    )


def test_la_contrasena_de_acceso_no_llega_al_registro_ni_a_la_respuesta(
    client, config_ldap, caplog
):
    caplog.set_level(logging.DEBUG)
    config_ldap.puerto = 1
    config_ldap.save()
    r = entrar(client, "gestor", "Mi-Clave-Privada")
    assert "Mi-Clave-Privada" not in r.content.decode() + caplog.text


def test_clave_vacia_conserva_la_anterior(admin):
    admin.post("/admin/ldap/", formulario())
    admin.post("/admin/ldap/", formulario(clave="", tiempo_maximo=9))
    c = ConfigLDAP.actual()
    assert (c.clave, c.tiempo_maximo) == ("Secreta-Enlace", 9)


@pytest.mark.parametrize("boton", ["guardar", "probar"])
@pytest.mark.parametrize(
    "cambio",
    [{"servidor": "malo.test"}, {"puerto": 2}, {"cifrado": "starttls"}, {"ca_pem": "otra"},
     {"usuario_enlace": "CN=y"}],
)  # fmt: skip
def test_cambiar_el_destino_exige_reescribir_la_clave(admin, cambio, boton):
    admin.post("/admin/ldap/", formulario())
    with patch.object(Directorio, "probar") as m:
        datos = formulario(clave="", **cambio)
        datos.pop("guardar")
        r = admin.post("/admin/ldap/", datos | {boton: ""})
    assert "hay que volver a escribir la contraseña" in r.content.decode()
    m.assert_not_called()
    assert ConfigLDAP.actual().servidor == "127.0.0.1"


def test_primera_configuracion_exige_clave(admin):
    r = admin.post("/admin/ldap/", formulario(clave=""))
    assert "La contraseña es obligatoria" in r.content.decode()
    assert ConfigLDAP.actual() is None


@pytest.mark.parametrize("servidor", ["ldap://x", "x/y", "x x", "x:636", "a\nb"])
def test_servidor_invalido(admin, servidor):
    admin.post("/admin/ldap/", formulario(servidor=servidor))
    assert ConfigLDAP.actual() is None


def test_configuracion_unica(config_ldap):
    with pytest.raises(IntegrityError):
        ConfigLDAP.objects.create(pk=2, servidor="x", clave_cifrada="x")


def test_otra_clave_maestra(client, config_ldap, settings):
    from cryptography.fernet import Fernet

    settings.CLAVE_MAESTRA = Fernet.generate_key()
    with pytest.raises(ErrorCifrado):
        _ = config_ldap.clave
    assert "no está disponible" in entrar(client, "gestor").content.decode()


# --- Mandato de cuenta de emergencia


def ejecutar(*claves, usuario="emergencia"):
    with patch("cuentas.management.commands.crear_cuenta_emergencia.getpass", side_effect=claves):
        call_command("crear_cuenta_emergencia", usuario)


def test_crear_y_recuperar_cuenta_de_emergencia(client):
    ejecutar("Una-Clave-Larga-1", "Una-Clave-Larga-1")
    Usuario.objects.update(is_active=False, rol="")
    ejecutar("Otra-Clave-Larga-2", "Otra-Clave-Larga-2")
    assert entrar(client, "emergencia", "Una-Clave-Larga-1").status_code == 200
    assert entrar(client, "emergencia", "Otra-Clave-Larga-2").status_code == 302
    assert Usuario.objects.get().es_admin


@pytest.mark.parametrize("claves", [("corta", "corta"), ("Una-Clave-Larga-1", "distinta")])
def test_cuenta_de_emergencia_con_clave_invalida(claves):
    with pytest.raises(CommandError):
        ejecutar(*claves)
    assert not Usuario.objects.exists()


def test_cuenta_de_emergencia_no_usurpa_un_usuario_de_ad(crear_usuario):
    crear_usuario("ana", guid_ad=uuid.uuid4())
    with pytest.raises(CommandError, match="Active Directory"):
        ejecutar("Una-Clave-Larga-1", "Una-Clave-Larga-1", usuario="ANA")


# --- Contraseña vacía: AD puede aceptarla como enlace anónimo (Samba no, por eso se simula)


@pytest.fixture
def directorio_permisivo(config_ldap):
    with patch("cuentas.directorio.ldap.initialize") as inicializar:
        con = inicializar.return_value
        atributos = {"objectGUID": [uuid.uuid4().bytes_le], "sAMAccountName": [b"gestor"]}
        con.search_st.return_value = [(DN, atributos)]
        config_ldap.ca_pem = ""
        yield Directorio(config_ldap), con


def test_directorio_permisivo_acepta_una_clave(directorio_permisivo):
    assert directorio_permisivo[0].autenticar("gestor", "x") is not None


@pytest.mark.parametrize("clave", ["", None, "a\0b"])
def test_clave_vacia_no_llega_al_directorio(directorio_permisivo, clave):
    directorio, con = directorio_permisivo
    assert directorio.autenticar("gestor", clave) is None
    con.simple_bind_s.assert_not_called()


def test_clave_de_enlace_vacia_no_llega_al_directorio(directorio_permisivo):
    directorio, con = directorio_permisivo
    directorio.config.clave = ""
    with pytest.raises(DirectorioNoDisponible):
        directorio.probar()
    con.simple_bind_s.assert_not_called()
