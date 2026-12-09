"""Validación opcional de firmas con @firma (#54), contra un servidor simulado."""

import base64
import hashlib
import io
import json
import re
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from lxml import etree
from procrastinate.contrib.django.models import ProcrastinateJob

from configuracion import afirma
from configuracion.models import ConfigAfirma
from solicitudes import firmas, informes
from solicitudes.models import Documento
from solicitudes.tasks import comprobar_firmas, validar_firmas, validar_firmas_afirma

from .test_firmas import _CA, _CLAVE_CA, INICIO, PDF, firmar

pytestmark = pytest.mark.django_db
VALIDA = "urn:afirma:dss:1.0:profile:XSS:resultmajor:ValidSignature"
INVALIDA = "urn:afirma:dss:1.0:profile:XSS:resultmajor:InvalidSignature"


def respuesta_dss(mayor, mensaje="", menor=""):
    dss = (
        '<dss:VerifyResponse xmlns:dss="urn:oasis:names:tc:dss:1.0:core:schema"><dss:Result>'
        f"<dss:ResultMajor>{mayor}</dss:ResultMajor>"
        + (f"<dss:ResultMinor>{menor}</dss:ResultMinor>" if menor else "")
        + f'<dss:ResultMessage xml:lang="es">{mensaje}</dss:ResultMessage>'
        "</dss:Result></dss:VerifyResponse>"
    )
    return (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body>'
        '<ns1:verifyResponse xmlns:ns1="http://soapinterop.org/">'
        f"<verifyReturn>{escape(dss)}</verifyReturn>"
        "</ns1:verifyResponse></soapenv:Body></soapenv:Envelope>"
    ).encode()


def fallo_soap(texto):
    return (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body>'
        f"<soapenv:Fault><faultcode>soapenv:Server</faultcode><faultstring>{texto}</faultstring>"
        "</soapenv:Fault></soapenv:Body></soapenv:Envelope>"
    ).encode()


class Afirma:
    """@firma simulado: guarda las peticiones y contesta lo que se le indique."""

    def __init__(self):
        self.peticiones = []
        self.respuesta = (200, respuesta_dss(VALIDA, "La firma es valida"))
        servidor = self

        class Manejador(BaseHTTPRequestHandler):
            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
                servidor.peticiones.append((self.path, dict(self.headers), cuerpo))
                codigo, contenido = servidor.respuesta
                self.send_response(codigo)
                self.send_header("Content-Type", "text/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(contenido)))
                self.end_headers()
                self.wfile.write(contenido)

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/afirmaws/services/"

    def ultima(self):
        """La petición DSS de la última llamada y su sobre SOAP."""
        _, _, cuerpo = self.peticiones[-1]
        sobre = etree.fromstring(cuerpo)
        texto = sobre.find(".//{http://soapinterop.org/}verify/dssXML").text
        return sobre, etree.fromstring(texto.encode())


@pytest.fixture
def servicio():
    s = Afirma()
    yield s
    s.http.shutdown()
    s.http.server_close()


def configurar(url, **otros):
    c = ConfigAfirma(
        pk=1, activo=True, url=url, id_aplicacion="ayto.comprobacion", usuario="app",
        tiempo_maximo=2, proxy_modo="ninguno",
    )  # fmt: skip
    for campo, valor in otros.items():
        setattr(c, campo, valor)
    c.clave = otros.pop("secreto", "contraseña")
    c.save()
    return c


@pytest.fixture
def config(servicio):
    return configurar(servicio.url)


def certificado_aplicacion(contrasena=b"p12"):
    """PKCS#12 con clave RSA, como el de la aplicación en el alta de @firma."""
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "app")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(nombre)
        .issuer_name(_CA.subject)
        .public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(INICIO)
        .not_valid_after(INICIO + timedelta(days=3650))
        .sign(_CLAVE_CA, hashes.SHA256())
    )
    cifrado = serialization.BestAvailableEncryption(contrasena)
    return pkcs12.serialize_key_and_certificates(b"app", clave, cert, None, cifrado), cert


# --- Petición y autenticación


def test_solo_se_envia_la_firma_y_su_huella(config, servicio):
    cms = base64.b64encode(b"cms de prueba").decode()
    huella = base64.b64encode(hashlib.sha256(b"x").digest()).decode()
    r = afirma.validar(config, cms, "http://www.w3.org/2001/04/xmlenc#sha256", huella)
    assert (r.estado, r.mensaje) == ("valida", "La firma es valida")
    ruta, cabeceras, cuerpo = servicio.peticiones[-1]
    assert ruta == "/afirmaws/services/DSSAfirmaVerify" and cabeceras["SOAPAction"] == '""'
    _, dss = servicio.ultima()
    n = {"dss": afirma.DSS, "ds": afirma.DS}
    assert dss.findtext("dss:OptionalInputs/dss:ClaimedIdentity/dss:Name", namespaces=n) == (
        "ayto.comprobacion"
    )
    assert dss.findtext("dss:SignatureObject/dss:Base64Signature", namespaces=n) == cms
    assert dss.findtext(".//dss:DocumentHash/ds:DigestValue", namespaces=n) == huella
    assert dss.find("dss:InputDocuments/dss:Document", namespaces=n) is None


@pytest.mark.parametrize("tipo", ["resumen", "texto"])
def test_usernametoken(servicio, tipo):
    c = configurar(servicio.url, tipo_contrasena=tipo)
    afirma.validar(c, "AA==", "http://www.w3.org/2001/04/xmlenc#sha256", "AA==")
    sobre, _ = servicio.ultima()
    n = {"wsse": afirma.WSSE, "wsu": afirma.WSU}
    token = sobre.find(".//wsse:UsernameToken", n)
    assert token.findtext("wsse:Username", namespaces=n) == "app"
    clave = token.find("wsse:Password", n)
    if tipo == "texto":
        assert clave.text == "contraseña" and clave.get("Type").endswith("#PasswordText")
    else:
        nonce = base64.b64decode(token.findtext("wsse:Nonce", namespaces=n))
        creado = token.findtext("wsu:Created", namespaces=n)
        esperado = hashlib.sha1(nonce + creado.encode() + "contraseña".encode()).digest()  # noqa: S324
        assert base64.b64decode(clave.text) == esperado
        assert clave.get("Type").endswith("#PasswordDigest") and "contraseña" not in str(
            servicio.peticiones[-1][2]
        )


def test_binarysecuritytoken_firma_el_cuerpo(servicio):
    p12, cert = certificado_aplicacion()
    secreto = json.dumps({"pkcs12": base64.b64encode(p12).decode(), "clave": "p12"})
    c = configurar(servicio.url, autenticacion="certificado", secreto=secreto)
    afirma.validar(c, "AA==", "http://www.w3.org/2001/04/xmlenc#sha256", "AA==")
    sobre, _ = servicio.ultima()
    n = {"wsse": afirma.WSSE, "wsu": afirma.WSU, "ds": afirma.DS, "s": afirma.SOAP}
    token = sobre.find(".//wsse:BinarySecurityToken", n)
    assert base64.b64decode(token.text) == cert.public_bytes(serialization.Encoding.DER)
    cuerpo = sobre.find("s:Body", n)
    referencia = sobre.find(".//ds:Reference", n)
    assert referencia.get("URI") == "#" + cuerpo.get(f"{{{afirma.WSU}}}Id")
    c14n = lambda e: etree.tostring(e, method="c14n", exclusive=True)  # noqa: E731
    huella = base64.b64encode(hashlib.sha256(c14n(cuerpo)).digest()).decode()
    assert referencia.findtext("ds:DigestValue", namespaces=n) == huella
    info = sobre.find(".//ds:SignedInfo", n)
    valor = base64.b64decode(sobre.findtext(".//ds:SignatureValue", namespaces=n))
    cert.public_key().verify(valor, c14n(info), padding.PKCS1v15(), hashes.SHA256())
    assert sobre.find(".//ds:KeyInfo//wsse:Reference", n).get("URI") == "#" + token.get(
        f"{{{afirma.WSU}}}Id"
    )


# --- Respuestas


@pytest.mark.parametrize(
    ("respuesta", "estado", "mensaje"),
    [
        (respuesta_dss(VALIDA, "La firma es valida"), "valida", "La firma es valida"),
        (respuesta_dss(INVALIDA, "Certificado revocado"), "no_valida", "Certificado revocado"),
        (
            respuesta_dss("urn:oasis:names:tc:dss:1.0:resultmajor:InsufficientInformation", "?"),
            "indeterminada",
            "?",
        ),
    ],
)
def test_resultados(config, servicio, respuesta, estado, mensaje):
    servicio.respuesta = (200, respuesta)
    r = afirma.validar(config, "AA==", "x", "AA==")
    assert (r.estado, r.mensaje) == (estado, mensaje)


@pytest.mark.parametrize(
    ("codigo", "contenido", "texto", "transitorio"),
    [
        (500, fallo_soap("Usuario no autorizado"), "ha rechazado la petición: Usuario no", False),
        (500, b"error interno", "error (HTTP 500)", True),
        (503, b"", "error (HTTP 503)", True),
        (401, b"", "error (HTTP 401)", False),
        (302, b"", "redirige", False),
        (200, b"no es xml", "no se puede leer", False),
        (
            200,
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>',
            "no se puede leer",
            False,
        ),
        (
            200,
            respuesta_dss("urn:oasis:names:tc:dss:1.0:resultmajor:RequesterError", "Firma mal"),
            "no ha podido validar la firma: Firma mal",
            False,
        ),
    ],
)
def test_errores(config, servicio, codigo, contenido, texto, transitorio):
    servicio.respuesta = (codigo, contenido)
    with pytest.raises(afirma.AfirmaNoDisponible, match=re.escape(texto)) as e:
        afirma.validar(config, "AA==", "x", "AA==")
    assert e.value.transitorio is transitorio


def test_sin_conexion_es_transitorio(db):
    c = configurar("http://127.0.0.1:9/afirmaws/services/")
    with pytest.raises(afirma.AfirmaNoDisponible, match="No se puede conectar") as e:
        afirma.validar(c, "AA==", "x", "AA==")
    assert e.value.transitorio


def test_probar_conexion(config, servicio):
    servicio.respuesta = (200, respuesta_dss(INVALIDA, "Certificado no reconocido"))
    assert "Conexión correcta" in afirma.probar(config)
    # Solo la firma de prueba y su huella: el texto firmado no viaja.
    assert b"Prueba de conexion" not in servicio.peticiones[-1][2]


# --- En la aplicación


@pytest.fixture
def fichero(crear_fichero, datos, dni):
    f = crear_fichero(estado="procesado", num_paginas=1, formato="pdf")
    datos.mkdir(exist_ok=True)
    (datos / f.archivo.name).write_bytes(firmar(PDF))
    comprobar_firmas(f)
    f.save()
    return f


def test_valida_las_firmas_del_fichero(config, servicio, fichero):
    assert validar_firmas(fichero, config) is False
    fichero.refresh_from_db()
    [f] = fichero.firmas
    assert f["afirma"]["estado"] == "valida" and f["nif"] == "12345678Z"
    _, dss = servicio.ultima()
    n = {"dss": afirma.DSS, "ds": afirma.DS}
    # Lo enviado es la firma del PDF y la huella de lo que firma, no el PDF.
    cms = base64.b64decode(dss.findtext(".//dss:Base64Signature", namespaces=n))
    assert cms[:1] == b"\x30" and b"%PDF" not in servicio.peticiones[-1][2]
    descripcion = firmas.describir(f)
    assert "validada con @firma" in "; ".join(descripcion["datos"])
    assert "confianza no verificada" not in firmas.en_una_linea(f)


def test_rechazo_es_una_alerta(config, servicio, fichero):
    servicio.respuesta = (200, respuesta_dss(INVALIDA, "Certificado revocado"))
    validar_firmas(fichero, config)
    [f] = fichero.firmas
    assert firmas.describir(f)["avisos"] == ["@firma no la considera válida: Certificado revocado"]


def test_si_afirma_no_responde_queda_pendiente_y_se_reintenta(config, servicio, fichero):
    servicio.respuesta = (503, b"")
    with pytest.raises(Exception, match=str(fichero.pk)) as e:
        validar_firmas_afirma(fichero.pk)
    assert type(e.value).__name__ == "ReintentarAfirma"
    fichero.refresh_from_db()
    assert fichero.firmas[0]["afirma"]["estado"] == "pendiente"
    assert "pendiente de validar con @firma" in firmas.describir(fichero.firmas[0])["datos"]
    assert fichero.estado == "procesado"


def test_sin_configurar_no_cambia_nada(fichero):
    validar_firmas_afirma(fichero.pk)
    fichero.refresh_from_db()
    assert "afirma" not in fichero.firmas[0]
    assert "confianza no verificada" in firmas.en_una_linea(fichero.firmas[0])


def test_boton_y_comando(config, servicio, fichero, gestor, dni):
    d = Documento.objects.create(fichero=fichero, tipo=dni, tipo_nombre="DNI", estado="analizado")
    html = gestor.get(f"/documentos/{d.pk}/").content.decode()
    assert "Validar con @firma" in html
    r = gestor.post(f"/documentos/{d.pk}/validar-firmas/", follow=True).content.decode()
    assert "Se validarán las firmas con @firma" in r
    assert ProcrastinateJob.objects.filter(task_name__endswith="validar_firmas_afirma").exists()
    fichero.refresh_from_db()
    assert fichero.firmas[0]["afirma"]["estado"] == "pendiente"
    call_command("validar_firmas", stdout=(salida := io.StringIO()))
    assert "PDF validados con @firma: 1; con alguna firma pendiente: 0" in salida.getvalue()
    call_command("validar_firmas", stdout=(salida := io.StringIO()))
    assert "PDF validados con @firma: 0" in salida.getvalue()
    datos_informe = informes.instantanea(fichero.envio)
    texto = informes.variables(datos_informe, "m")["documentos"]
    assert "validada con @firma" in texto


def test_boton_sin_configurar(fichero, gestor, dni):
    d = Documento.objects.create(fichero=fichero, tipo=dni, tipo_nombre="DNI", estado="analizado")
    assert "Validar con @firma" not in gestor.get(f"/documentos/{d.pk}/").content.decode()
    r = gestor.post(f"/documentos/{d.pk}/validar-firmas/", follow=True).content.decode()
    assert "no está activada" in r


# --- Configuración


def test_pantalla_de_configuracion(admin, servicio):
    datos = {
        "activo": "on", "url": servicio.url, "id_aplicacion": "ayto", "autenticacion": "usuario",
        "usuario": "app", "tipo_contrasena": "resumen", "parametro": "dssXML",
        "ca_sistema": "on", "tls_estricto": "on", "proxy_modo": "ninguno", "tiempo_maximo": "5",
        "clave": "secreta",
    }  # fmt: skip
    r = admin.post("/admin/afirma/", datos, follow=True).content.decode()
    assert "Configuración guardada" in r and "secreta" not in r
    c = ConfigAfirma.actual()
    assert c.clave == "secreta" and c.activo
    r = admin.post("/admin/afirma/", datos | {"clave": "", "probar": "1"}, follow=True)
    assert "Conexión correcta" in r.content.decode()


def test_configuracion_con_certificado(admin, servicio):
    p12, _ = certificado_aplicacion()
    datos = {
        "activo": "on", "url": servicio.url, "id_aplicacion": "ayto",
        "autenticacion": "certificado", "tipo_contrasena": "resumen", "parametro": "dssXML",
        "ca_sistema": "on", "tls_estricto": "on", "proxy_modo": "ninguno", "tiempo_maximo": "5",
    }  # fmt: skip
    mal = admin.post(
        "/admin/afirma/",
        datos | {"clave": "otra", "certificado": SimpleUploadedFile("a.p12", p12)},
    ).content.decode()
    assert "No se puede abrir el certificado con esa contraseña" in mal
    bien = admin.post(
        "/admin/afirma/",
        datos | {"clave": "p12", "certificado": SimpleUploadedFile("a.p12", p12)},
        follow=True,
    ).content.decode()
    assert "Configuración guardada" in bien
    secreto = json.loads(ConfigAfirma.actual().clave)
    assert base64.b64decode(secreto["pkcs12"]) == p12
    # Sin volver a subirlo ni escribir la contraseña, se conserva.
    r = admin.post("/admin/afirma/", datos | {"tiempo_maximo": "6"}, follow=True).content.decode()
    assert "Configuración guardada" in r and json.loads(ConfigAfirma.actual().clave) == secreto
    clave_ec = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ec")])
    cert_ec = (
        x509.CertificateBuilder()
        .subject_name(nombre)
        .issuer_name(nombre)
        .public_key(clave_ec.public_key())
        .serial_number(1)
        .not_valid_before(INICIO)
        .not_valid_after(INICIO + timedelta(days=30))
        .sign(clave_ec, hashes.SHA256())
    )
    ecdsa = pkcs12.serialize_key_and_certificates(
        b"x", clave_ec, cert_ec, None, serialization.BestAvailableEncryption(b"p12")
    )
    r = admin.post(
        "/admin/afirma/", datos | {"clave": "", "certificado": SimpleUploadedFile("b.p12", ecdsa)}
    ).content.decode()
    assert "clave privada RSA" in r


@pytest.mark.parametrize("activa", [True, False])
def test_al_procesar_se_valida_solo_si_esta_activa(servicio, crear_fichero, monkeypatch, activa):
    from solicitudes import tasks

    configurar(servicio.url, activo=activa)
    f = crear_fichero(estado="pendiente", formato="pdf")

    def leer(fichero):
        fichero.num_paginas = 1
        fichero.firmas = [{"campo": "Firma1", "integra": True}]

    monkeypatch.setattr(tasks, "_leer", leer)
    tasks.procesar_fichero(f.pk)
    f.refresh_from_db()
    encolada = ProcrastinateJob.objects.filter(task_name__endswith="validar_firmas_afirma")
    assert encolada.exists() is activa
    assert ("afirma" in f.firmas[0]) is activa
