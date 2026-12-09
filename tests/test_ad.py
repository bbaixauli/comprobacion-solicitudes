"""Integración contra un Active Directory real (Samba AD DC en contenedor)."""

import os

import pytest
from django.test import RequestFactory

from cuentas.backends import ADBackend
from cuentas.directorio import Directorio, DirectorioNoDisponible
from cuentas.models import Usuario

from .conftest import CLAVE, USUARIOS_DN

pytestmark = [pytest.mark.ad, pytest.mark.django_db]


def entrar(client, usuario, clave=CLAVE):
    return client.post("/entrar/", {"username": usuario, "password": clave})


@pytest.mark.parametrize(
    ("usuario", "rol"),
    [
        ("gestor", "gestor"),
        ("admin", "admin"),
        ("ambos", "admin"),
        ("anidado", "gestor"),
        ("GESTOR", "gestor"),
        ("gestor@pruebas.test", "gestor"),
    ],
)
def test_acceso_segun_grupo(client, config_ldap, usuario, rol):
    assert entrar(client, usuario).status_code == 302
    u = Usuario.objects.get()
    assert u.rol == rol
    assert u.username == usuario.split("@")[0].lower()
    assert not u.has_usable_password()
    assert client.get("/").status_code == 200
    assert client.get("/admin/ldap/").status_code == (200 if rol == "admin" else 403)


@pytest.mark.parametrize(
    ("usuario", "clave"),
    [
        ("gestor", "incorrecta"),
        ("gestor", ""),
        ("gestor", "   "),
        ("inexistente", CLAVE),
        ("singrupo", CLAVE),
        ("deshabilitado", CLAVE),
        ("*", CLAVE),
        ("gest*", CLAVE),
        ("gestor)(objectClass=*", CLAVE),
        ("x)(|(sAMAccountName=gestor", CLAVE),
        ("gestor\\", CLAVE),
        (f"CN=gestor,{USUARIOS_DN}", CLAVE),
    ],
)
def test_acceso_denegado(client, config_ldap, usuario, clave):
    assert entrar(client, usuario, clave).status_code == 200
    assert client.get("/").status_code == 302


@pytest.mark.parametrize("clave", ["", None, "a\0b"])
def test_directorio_rechaza_claves_vacias_o_nulas(config_ldap, clave):
    assert Directorio(config_ldap).autenticar("gestor", clave) is None


def test_guid_identifica_a_la_persona(config_ldap):
    d = Directorio(config_ldap)
    uno, dos = d.autenticar("gestor", CLAVE), d.autenticar("GESTOR", CLAVE)
    assert uno.guid == dos.guid != d.autenticar("admin", CLAVE).guid


def test_perder_el_grupo_retira_el_rol(client, config_ldap):
    entrar(client, "gestor")
    config_ldap.grupo_gestores = config_ldap.grupo_admins
    config_ldap.save()
    peticion = RequestFactory().post("/entrar/")
    assert ADBackend().authenticate(peticion, "gestor", CLAVE) is None
    assert Usuario.objects.get().rol == ""
    assert client.get("/").status_code == 403


def test_starttls(config_ldap):
    config_ldap.cifrado = "starttls"
    config_ldap.puerto = int(os.environ.get("AD_PRUEBAS_LDAP", "3890"))
    assert Directorio(config_ldap).autenticar("gestor", CLAVE).rol == "gestor"


@pytest.mark.parametrize("cifrado", ["ldaps", "starttls"])
def test_certificado_no_confiable(config_ldap, cifrado):
    config_ldap.ca_pem = ""  # solo CA del sistema
    config_ldap.cifrado = cifrado
    if cifrado == "starttls":
        config_ldap.puerto = int(os.environ.get("AD_PRUEBAS_LDAP", "3890"))
    with pytest.raises(DirectorioNoDisponible, match="certificado"):
        Directorio(config_ldap).autenticar("gestor", CLAVE)


def test_certificado_de_otro_nombre(config_ldap):
    # Conecta igual, pero el certificado solo vale para 127.0.0.1.
    config_ldap.servidor = "localhost"
    with pytest.raises(DirectorioNoDisponible, match="hostname"):
        Directorio(config_ldap).autenticar("gestor", CLAVE)


def test_probar(config_ldap):
    d = Directorio(config_ldap)
    assert d.probar() == "Conexión correcta"
    assert d.probar("anidado").endswith("Gestión")
    assert d.probar("singrupo").endswith("Sin acceso")
    assert "no se encuentra la cuenta de prueba" in d.probar("nadie")


@pytest.mark.parametrize(
    ("campo", "valor", "mensaje"),
    [
        ("base_dn", "DC=otro,DC=test", "DN base"),
        ("grupo_gestores", "CN=no,DC=pruebas,DC=test", "grupo con perfil de gestión"),
        ("grupo_admins", "no es un dn", "grupo con perfil de administración"),
        ("grupo_admins", f"CN=gestor,{USUARIOS_DN}", "grupo con perfil de administración"),
        ("usuario_enlace", f"CN=no,{USUARIOS_DN}", "enlace no son correctas"),
        ("puerto", 1, "No se puede conectar"),
    ],
)
def test_probar_explica_el_error(config_ldap, campo, valor, mensaje):
    setattr(config_ldap, campo, valor)
    with pytest.raises(DirectorioNoDisponible, match=mensaje) as e:
        Directorio(config_ldap).probar()
    assert CLAVE not in str(e.value)


def test_probar_desde_la_pantalla_no_guarda(client, crear_usuario, config_ldap):
    client.force_login(crear_usuario("emergencia", "admin"), "cuentas.backends.LocalBackend")
    datos = {
        c: getattr(config_ldap, c)
        for c in ("servidor", "puerto", "cifrado", "ca_pem", "base_dn", "usuario_enlace",
                  "grupo_gestores", "grupo_admins")
    }  # fmt: skip
    r = client.post(
        "/admin/ldap/", {**datos, "tiempo_maximo": 9, "clave": CLAVE, "probar": "", "activo": "on"}
    )
    assert "Conexión correcta" in r.content.decode()
    config_ldap.refresh_from_db()
    assert config_ldap.tiempo_maximo == 5


def test_guid_coincide_con_el_que_muestra_ad(config_ldap):
    d = Directorio(config_ldap)
    guid = d.autenticar("gestor", CLAVE).guid
    with d._enlace() as con:
        r = con.search_s(f"<GUID={guid}>", 0, "(objectClass=user)", ["sAMAccountName"])
    assert r[0][1]["sAMAccountName"] == [b"gestor"]
