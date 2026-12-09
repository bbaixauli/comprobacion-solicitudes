"""Validación de firmas con @firma (servicio DSSAfirmaVerify, OASIS-DSS), opcional (#54).

Solo se envía la firma (CMS) y la huella de lo que firma, nunca el documento. @firma comprueba
lo que la aplicación no puede en local: si el prestador es de confianza y si el certificado
estaba revocado al firmar (N4–N5).

La petición DSS va como texto en el único parámetro de la operación `verify` (SOAP 1.1, estilo
RPC), con la cabecera WS-Security que pida el alta: UsernameToken o BinarySecurityToken.
"""

import base64
import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from xml.etree.ElementTree import ParseError

import httpx2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from lxml import etree

from config.diagnostico import TIEMPO, causa, diagnosticar_url
from config.tls import CANoValida, contexto
from cuentas.cifrado import ErrorCifrado

SERVICIO = "DSSAfirmaVerify"
MAX_RESPUESTA = 2 * 1024 * 1024

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
DS = "http://www.w3.org/2000/09/xmldsig#"
DSS = "urn:oasis:names:tc:dss:1.0:core:schema"
VR = "urn:oasis:names:tc:dss-x:1.0:profiles:verificationreport:schema#"
OPERACION = "http://soapinterop.org/"
TOKEN = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"  # noqa: S105 — es un espacio de nombres
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"


class AfirmaNoDisponible(Exception):
    """El mensaje se muestra al usuario: no debe contener secretos ni documentos."""

    def __init__(self, mensaje, transitorio=False):
        super().__init__(mensaje)
        self.transitorio = transitorio


@dataclass
class Resultado:
    estado: str  # valida, no_valida, indeterminada
    mensaje: str
    detalle: str = ""

    def como_dato(self):
        return {
            "estado": self.estado,
            "mensaje": self.mensaje[:500],
            "detalle": self.detalle[:300],
            "fecha": datetime.now(UTC).isoformat(),
        }


# --- Petición


def peticion(id_aplicacion, cms, algoritmo, huella):
    """dss:VerifyRequest con la firma y la huella de lo firmado (todo en base64)."""
    n = {"dss": DSS, "ds": DS, "vr": VR}
    raiz = etree.Element(
        f"{{{DSS}}}VerifyRequest", nsmap=n, Profile="urn:afirma:dss:1.0:profile:XSS"
    )
    entrada = etree.SubElement(
        etree.SubElement(raiz, f"{{{DSS}}}InputDocuments"), f"{{{DSS}}}DocumentHash"
    )
    etree.SubElement(entrada, f"{{{DS}}}DigestMethod", Algorithm=algoritmo)
    etree.SubElement(entrada, f"{{{DS}}}DigestValue").text = huella
    opciones = etree.SubElement(raiz, f"{{{DSS}}}OptionalInputs")
    identidad = etree.SubElement(opciones, f"{{{DSS}}}ClaimedIdentity")
    etree.SubElement(identidad, f"{{{DSS}}}Name").text = id_aplicacion
    etree.SubElement(opciones, f"{{{DSS}}}ReturnReadableCertificateInfo")
    informe = etree.SubElement(
        etree.SubElement(opciones, f"{{{VR}}}ReturnVerificationReport"), f"{{{VR}}}ReportOptions"
    )
    etree.SubElement(informe, f"{{{VR}}}IncludeCertificateValues").text = "false"
    etree.SubElement(
        informe, f"{{{VR}}}ReportDetailLevel"
    ).text = "urn:oasis:names:tc:dss:1.0:reportdetail:noDetails"
    objeto = etree.SubElement(raiz, f"{{{DSS}}}SignatureObject")
    etree.SubElement(objeto, f"{{{DSS}}}Base64Signature").text = cms
    return etree.tostring(raiz, encoding="unicode")


def _secreto(config):
    if config.autenticacion == config.Autenticacion.CERTIFICADO:
        try:
            datos = json.loads(config.clave)
            clave, certificado, _ = pkcs12.load_key_and_certificates(
                base64.b64decode(datos["pkcs12"]), datos["clave"].encode() or None
            )
        except (ValueError, KeyError, TypeError) as e:
            raise AfirmaNoDisponible(
                "El certificado guardado no se puede leer. Súbelo de nuevo"
            ) from e
        return clave, certificado
    return config.clave


def sobre(config, dss_xml):
    """Mensaje SOAP con la petición y la cabecera WS-Security."""
    n = {"soapenv": SOAP, "wsu": WSU}
    envoltura = etree.Element(f"{{{SOAP}}}Envelope", nsmap=n)
    cabecera = etree.SubElement(envoltura, f"{{{SOAP}}}Header")
    cuerpo = etree.SubElement(envoltura, f"{{{SOAP}}}Body")
    cuerpo.set(f"{{{WSU}}}Id", f"cuerpo-{uuid.uuid4().hex}")
    operacion = etree.SubElement(cuerpo, f"{{{OPERACION}}}verify", nsmap={"ns": OPERACION})
    etree.SubElement(operacion, config.parametro).text = dss_xml
    seguridad = etree.SubElement(
        cabecera,
        f"{{{WSSE}}}Security",
        nsmap={"wsse": WSSE},
        attrib={f"{{{SOAP}}}mustUnderstand": "1"},
    )
    secreto = _secreto(config)
    if config.autenticacion == config.Autenticacion.CERTIFICADO:
        _firmar_cuerpo(seguridad, cuerpo, *secreto)
    else:
        _usuario(seguridad, config.usuario, secreto, config.tipo_contrasena)
    return etree.tostring(envoltura, xml_declaration=True, encoding="utf-8")


def _usuario(seguridad, usuario, contrasena, tipo):
    """UsernameToken; con resumen: base64(SHA-1(nonce + creado + contraseña))."""
    token = etree.SubElement(seguridad, f"{{{WSSE}}}UsernameToken")
    token.set(f"{{{WSU}}}Id", f"usuario-{uuid.uuid4().hex}")
    etree.SubElement(token, f"{{{WSSE}}}Username").text = usuario
    nonce = secrets.token_bytes(16)
    creado = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if tipo == "resumen":
        # SHA-1: lo fija el estándar (UsernameToken Profile 1.0).
        resumen = hashlib.sha1(nonce + creado.encode() + contrasena.encode())  # noqa: S324
        valor = base64.b64encode(resumen.digest())
        tipo_uri = f"{TOKEN}username-token-profile-1.0#PasswordDigest"
        etree.SubElement(token, f"{{{WSSE}}}Password", Type=tipo_uri).text = valor.decode()
    else:
        tipo_uri = f"{TOKEN}username-token-profile-1.0#PasswordText"
        etree.SubElement(token, f"{{{WSSE}}}Password", Type=tipo_uri).text = contrasena
    codificacion = f"{TOKEN}soap-message-security-1.0#Base64Binary"
    etree.SubElement(token, f"{{{WSSE}}}Nonce", EncodingType=codificacion).text = base64.b64encode(
        nonce
    ).decode()
    etree.SubElement(token, f"{{{WSU}}}Created").text = creado


def _c14n(elemento):
    return etree.tostring(elemento, method="c14n", exclusive=True, with_comments=False)


def _firmar_cuerpo(seguridad, cuerpo, clave, certificado):
    """BinarySecurityToken: firma XML del cuerpo (exc-c14n, RSA-SHA256) con el certificado."""
    if not isinstance(clave, rsa.RSAPrivateKey):
        raise AfirmaNoDisponible("El certificado de la aplicación debe tener clave RSA")
    id_token = f"X509-{uuid.uuid4().hex}"
    token = etree.SubElement(
        seguridad,
        f"{{{WSSE}}}BinarySecurityToken",
        EncodingType=f"{TOKEN}soap-message-security-1.0#Base64Binary",
        ValueType=f"{TOKEN}x509-token-profile-1.0#X509v3",
    )
    token.set(f"{{{WSU}}}Id", id_token)
    token.text = base64.b64encode(certificado.public_bytes(serialization.Encoding.DER)).decode()
    firma = etree.SubElement(seguridad, f"{{{DS}}}Signature", nsmap={"ds": DS})
    info = etree.SubElement(firma, f"{{{DS}}}SignedInfo")
    etree.SubElement(info, f"{{{DS}}}CanonicalizationMethod", Algorithm=EXC_C14N)
    etree.SubElement(
        info,
        f"{{{DS}}}SignatureMethod",
        Algorithm="http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
    )
    referencia = etree.SubElement(info, f"{{{DS}}}Reference", URI="#" + cuerpo.get(f"{{{WSU}}}Id"))
    transformaciones = etree.SubElement(referencia, f"{{{DS}}}Transforms")
    etree.SubElement(transformaciones, f"{{{DS}}}Transform", Algorithm=EXC_C14N)
    etree.SubElement(
        referencia, f"{{{DS}}}DigestMethod", Algorithm="http://www.w3.org/2001/04/xmlenc#sha256"
    )
    etree.SubElement(referencia, f"{{{DS}}}DigestValue").text = base64.b64encode(
        hashlib.sha256(_c14n(cuerpo)).digest()
    ).decode()
    valor = clave.sign(_c14n(info), padding.PKCS1v15(), hashes.SHA256())
    etree.SubElement(firma, f"{{{DS}}}SignatureValue").text = base64.b64encode(valor).decode()
    referencia_token = etree.SubElement(
        etree.SubElement(
            etree.SubElement(firma, f"{{{DS}}}KeyInfo"), f"{{{WSSE}}}SecurityTokenReference"
        ),
        f"{{{WSSE}}}Reference",
        URI=f"#{id_token}",
        ValueType=f"{TOKEN}x509-token-profile-1.0#X509v3",
    )
    return referencia_token


# --- Respuesta


def _local(etiqueta):
    return etiqueta.rsplit("}", 1)[-1]


def _xml(texto, que):
    try:
        return ElementTree.fromstring(texto, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError) as e:
        raise AfirmaNoDisponible(f"@firma ha devuelto {que} que no se puede leer") from e


def leer(contenido):
    """Resultado de la respuesta SOAP. Un SOAP Fault es un rechazo de la petición."""
    raiz = _xml(contenido, "una respuesta")
    cuerpo = next((e for e in raiz if _local(e.tag) == "Body"), None)
    if cuerpo is None or not len(cuerpo):
        raise AfirmaNoDisponible("@firma ha devuelto una respuesta vacía")
    respuesta = cuerpo[0]
    if _local(respuesta.tag) == "Fault":
        texto = next((e.text for e in respuesta.iter() if _local(e.tag) == "faultstring"), "")
        raise AfirmaNoDisponible(f"@firma ha rechazado la petición: {(texto or '').strip()[:300]}")
    devuelto = next((e.text for e in respuesta.iter() if e is not respuesta and e.text), "")
    dss = _xml(devuelto.strip(), "un resultado")
    resultado = next((e for e in dss if _local(e.tag) == "Result"), None)
    if resultado is None:
        raise AfirmaNoDisponible("@firma ha devuelto un resultado sin conclusión")
    campos = {_local(e.tag): (e.text or "").strip() for e in resultado}
    mayor, menor = campos.get("ResultMajor", ""), campos.get("ResultMinor", "")
    mensaje = campos.get("ResultMessage", "")
    if mayor.endswith(":ValidSignature") or mayor.endswith(":resultmajor:Success"):
        return Resultado("valida", mensaje or "La firma es válida", menor)
    if mayor.endswith(":InvalidSignature"):
        return Resultado("no_valida", mensaje or "La firma no es válida", menor)
    if mayor.endswith(":RequesterError") or mayor.endswith(":ResponderError"):
        raise AfirmaNoDisponible(
            f"@firma no ha podido validar la firma: {mensaje or mayor}"[:300],
            transitorio=mayor.endswith(":ResponderError"),
        )
    return Resultado("indeterminada", mensaje or "@firma no ha podido determinar su validez", menor)


# --- Conexión


def _cliente_http(config):
    verificar = contexto(config.ca_pem, config.ca_sistema, config.tls_estricto)
    entorno = config.proxy_modo == "entorno"
    return httpx2.Client(
        verify=verificar,
        timeout=config.tiempo_maximo,
        # Sin redirecciones: las credenciales solo van a la dirección configurada.
        follow_redirects=False,
        trust_env=entorno,
        proxy=None if entorno else config.proxy() or None,
    )


def _servicio(config):
    return config.url.rstrip("/") + "/" + SERVICIO


def validar(config, cms, algoritmo, huella):
    """Valida una firma. Lanza AfirmaNoDisponible si no hay respuesta útil."""
    try:
        mensaje = sobre(config, peticion(config.id_aplicacion, cms, algoritmo, huella))
        with _cliente_http(config) as cliente:
            r = cliente.post(
                _servicio(config),
                content=mensaje,
                headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'},
            )
    except (ErrorCifrado, CANoValida) as e:
        raise AfirmaNoDisponible(str(e)) from e
    except httpx2.TimeoutException as e:
        raise AfirmaNoDisponible("@firma no ha respondido a tiempo", True) from e
    except httpx2.HTTPError as e:
        raise AfirmaNoDisponible(f"No se puede conectar con @firma: {causa(e)}", True) from e
    if len(r.content) > MAX_RESPUESTA:
        raise AfirmaNoDisponible("La respuesta de @firma es demasiado grande")
    if r.status_code not in (200, 500):  # SOAP 1.1 devuelve los Fault con 500
        if 300 <= r.status_code < 400:
            raise AfirmaNoDisponible(
                f"@firma redirige a otra dirección (HTTP {r.status_code}). Revisa la dirección"
            )
        transitorio = r.status_code in (408, 429) or r.status_code >= 500
        raise AfirmaNoDisponible(f"@firma ha devuelto un error (HTTP {r.status_code})", transitorio)
    try:
        return leer(r.content)
    except AfirmaNoDisponible:
        if r.status_code == 500 and b"Fault" not in r.content:
            raise AfirmaNoDisponible("@firma ha devuelto un error (HTTP 500)", True) from None
        raise


def probar(config):
    """Envía una firma de prueba, hecha al momento: basta con que @firma la evalúe."""
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificado = _certificado_de_prueba(clave)
    datos = b"Prueba de conexion con @firma"
    cms = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(datos)
        .add_signer(certificado, clave, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature])
    )
    resultado = validar(
        config,
        base64.b64encode(cms).decode(),
        "http://www.w3.org/2001/04/xmlenc#sha256",
        base64.b64encode(hashlib.sha256(datos).digest()).decode(),
    )
    # Un certificado inventado no es de confianza: lo esperable es que no la dé por válida.
    return f"Conexión correcta: @firma ha evaluado una firma de prueba ({resultado.mensaje})"


def _certificado_de_prueba(clave):
    from datetime import timedelta

    from cryptography import x509
    from cryptography.x509.oid import NameOID

    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Prueba de conexion")])
    ahora = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(nombre)
        .issuer_name(nombre)
        .public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - timedelta(minutes=5))
        .not_valid_after(ahora + timedelta(days=1))
        .sign(clave, hashes.SHA256())
    )


def diagnosticar(config):
    """Informe de la conexión, sin enviar credenciales."""

    def pedir():
        with _cliente_http(config) as c:
            return c.get(_servicio(config) + "?wsdl", timeout=TIEMPO).status_code

    return diagnosticar_url(
        config.url,
        config.proxy(),
        lambda estricto: contexto(config.ca_pem, config.ca_sistema, estricto),
        config.tls_estricto,
        pedir,
    )
