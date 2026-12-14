"""Conexión con Active Directory sin cifrar, para cuando el certificado no funciona (#59)."""

import os
import socket
import threading
from unittest.mock import MagicMock, patch

import ldap
import pytest

from cuentas.directorio import Directorio, DirectorioNoDisponible
from cuentas.models import ConfigLDAP

from .conftest import CLAVE
from .test_acceso import formulario

pytestmark = pytest.mark.django_db
PUERTO_LDAP = int(os.environ.get("AD_PRUEBAS_LDAP", "3890"))


def sin_cifrar(**otros):
    datos = {"servidor": "127.0.0.1", "puerto": 389, "cifrado": "ninguno", "usuario_enlace": "x"}
    return ConfigLDAP(**datos | otros)


@pytest.fixture
def con():
    con = MagicMock()
    with patch.object(ldap, "initialize", return_value=con) as inicio:
        con.inicio = inicio
        yield con


def test_no_usa_tls(con):
    c = sin_cifrar(ca_pem="no es una CA")
    c.clave = "x"
    with Directorio(c)._enlace():
        pass
    con.inicio.assert_called_once_with("ldap://127.0.0.1:389")
    con.start_tls_s.assert_not_called()
    opciones = {a.args[0] for a in con.set_option.call_args_list}
    assert not opciones & {ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_CACERTFILE}
    con.simple_bind_s.assert_called_once_with("x", "x")


@pytest.mark.parametrize("error", [ldap.STRONG_AUTH_REQUIRED, ldap.CONFIDENTIALITY_REQUIRED])
def test_si_el_servidor_exige_cifrado(con, error):
    con.simple_bind_s.side_effect = error({"desc": "Strong(er) authentication required"})
    c = sin_cifrar()
    c.clave = "x"
    with pytest.raises(DirectorioNoDisponible, match="Usa LDAPS o StartTLS"):
        Directorio(c).probar()


def test_diagnostico_sin_tls():
    with socket.create_server(("127.0.0.1", 0)) as s:
        threading.Thread(target=lambda: s.accept()[0].close(), daemon=True).start()
        # La CA no se usa: aunque no sea válida, no interrumpe el diagnóstico.
        i = Directorio(sin_cifrar(ca_pem="no es una CA", puerto=s.getsockname()[1])).diagnosticar()
    pasos = {p.nombre: p for p in i.pasos}
    assert i.bien and "TLS" not in pasos and "Certificado" not in pasos
    assert "en claro" in pasos["Cifrado"].texto and i.certificados == []
    assert "no va cifrada" in " ".join(i.consejos)


def test_pantalla(admin):
    r = admin.post("/admin/ldap/", formulario(puerto=389), follow=True).content.decode()
    assert "no va cifrada" not in r
    r = admin.post("/admin/ldap/", formulario(puerto=389, cifrado="ninguno"), follow=True)
    html = r.content.decode()
    assert "Configuración guardada" in html and "no va cifrada" in html
    assert ConfigLDAP.actual().cifrado == "ninguno"
    assert "Sin cifrar (no recomendado)" in admin.get("/admin/ldap/").content.decode()


def test_pasar_a_sin_cifrar_exige_reescribir_la_clave(admin):
    admin.post("/admin/ldap/", formulario())
    r = admin.post("/admin/ldap/", formulario(clave="", cifrado="ninguno"))
    assert "hay que volver a escribir la contraseña" in r.content.decode()
    assert ConfigLDAP.actual().cifrado == "ldaps"


# --- Contra el AD de pruebas


@pytest.mark.ad
def test_entrar_sin_cifrar(config_ldap):
    config_ldap.cifrado, config_ldap.puerto, config_ldap.ca_pem = "ninguno", PUERTO_LDAP, ""
    d = Directorio(config_ldap)
    assert d.autenticar("gestor", CLAVE).rol == "gestor"
    assert d.probar("admin").endswith("Administración")
    assert d.diagnosticar().bien
