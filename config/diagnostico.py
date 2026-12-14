"""Por qué falla una conexión. Solo para administradores; no envía claves."""

import base64
import ipaddress
import socket
import ssl
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment

from cryptography import x509
from cryptography.hazmat.primitives import hashes

TIEMPO = 8
MAX_CABECERAS = 65536
# Petición StartTLS de LDAP (RFC 4511), con identificador 1.
STARTTLS = bytes.fromhex("301d02010177188016") + b"1.3.6.1.4.1.1466.20037"


class Fallo(Exception):
    pass


@dataclass
class Paso:
    nombre: str
    bien: bool
    texto: str


@dataclass
class Informe:
    pasos: list = field(default_factory=list)
    certificados: list = field(default_factory=list)
    consejos: list = field(default_factory=list)

    def anotar(self, nombre, bien, texto):
        self.pasos.append(Paso(nombre, bien, texto))

    @property
    def bien(self):
        return all(p.bien for p in self.pasos)


# --- Causa de un error


def causa(error):
    """Explicación breve de un error de red, siguiendo su cadena de causas."""
    visto, e = set(), error
    while e is not None and id(e) not in visto:
        visto.add(id(e))
        if isinstance(e, ssl.SSLCertVerificationError):
            return f"el certificado del servidor no es válido ({e.verify_message})"
        if isinstance(e, ssl.SSLError):
            if "WRONG_VERSION" in str(e) or "HTTP_REQUEST" in str(e):
                return "el servidor no habla TLS en ese puerto"
            return f"falla el cifrado TLS ({e.reason or type(e).__name__})"
        if isinstance(e, socket.gaierror):
            return "no se encuentra el nombre del servidor"
        if isinstance(e, ConnectionRefusedError):
            return "el servidor rechaza la conexión"
        if isinstance(e, TimeoutError):
            return "no responde a tiempo"
        if type(e).__name__ == "ProxyError":
            return f"el proxy no permite la conexión ({e})"
        if isinstance(e, OSError) and e.strerror:
            return e.strerror
        e = e.__cause__ or e.__context__
    return _por_texto(str(error))


def _por_texto(texto):
    """Algunas bibliotecas solo conservan el texto del error original."""
    for clave, mensaje in (
        ("CERTIFICATE_VERIFY_FAILED", "el certificado del servidor no es válido"),
        ("WRONG_VERSION_NUMBER", "el servidor no habla TLS en ese puerto"),
        ("Name or service not known", "no se encuentra el nombre del servidor"),
        ("refused", "el servidor rechaza la conexión"),
    ):
        if clave in texto:
            return mensaje
    return "causa desconocida"


# --- Proxy


def proxy_del_entorno(esquema, servidor, puerto):
    """El que usaría la aplicación según HTTPS_PROXY, HTTP_PROXY, ALL_PROXY y NO_PROXY."""
    if proxy_bypass_environment(f"{servidor}:{puerto}"):
        return ""
    entorno = getproxies_environment()
    return entorno.get(esquema) or entorno.get("all") or ""


def sin_credenciales(url):
    partes = urlsplit(url if "://" in url else f"http://{url}")
    return f"{partes.scheme}://{partes.hostname}:{partes.port or 80}"


def _por_proxy(proxy, servidor, puerto, tunel):
    partes = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    if partes.scheme != "http" or not partes.hostname:
        raise Fallo("solo se pueden diagnosticar proxies http://")
    s = socket.create_connection((partes.hostname, partes.port or 80), TIEMPO)
    if not tunel:
        return s
    try:
        destino = f"[{servidor}]" if ":" in servidor else servidor
        orden = f"CONNECT {destino}:{puerto} HTTP/1.1\r\nHost: {destino}:{puerto}\r\n"
        if partes.username:
            par = f"{unquote(partes.username)}:{unquote(partes.password or '')}"
            orden += f"Proxy-Authorization: Basic {base64.b64encode(par.encode()).decode()}\r\n"
        s.sendall(f"{orden}\r\n".encode())
        respuesta = b""
        while b"\r\n\r\n" not in respuesta:
            trozo = s.recv(4096)
            if not trozo or len(respuesta) > MAX_CABECERAS:
                raise Fallo("el proxy ha cerrado la conexión")
            respuesta += trozo
        estado = respuesta.split(b"\r\n")[0].decode("latin-1").split(" ", 2)
        if len(estado) < 2 or estado[1] != "200":
            raise Fallo(f"el proxy responde {' '.join(estado[1:])[:100] or 'algo inesperado'}")
        return s
    except BaseException:
        s.close()
        raise


# --- TLS


def describir(der):
    c = x509.load_der_x509_certificate(der)
    try:
        san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        nombres = san.get_values_for_type(x509.DNSName)
        nombres += [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    except (x509.ExtensionNotFound, ValueError):
        nombres = []
    return {
        "sujeto": c.subject.rfc4514_string() or "(vacío)",
        "emisor": c.issuer.rfc4514_string() or "(vacío)",
        "desde": c.not_valid_before_utc,
        "hasta": c.not_valid_after_utc,
        "nombres": nombres,
        "huella": c.fingerprint(hashes.SHA256()).hex(":").upper(),
    }


def _cadena(abrir, servidor):
    """Certificados que presenta el servidor, sin darlos por buenos ni enviar nada."""
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    with abrir() as s, c.wrap_socket(s, server_hostname=servidor) as t:
        return [describir(der) for der in t.get_unverified_chain()]


def _verificar(abrir, servidor, contexto):
    """None si el certificado es válido; si no, el error."""
    try:
        with abrir() as s, contexto.wrap_socket(s, server_hostname=servidor) as t:
            return t.version(), None
    except ssl.SSLCertVerificationError as e:
        return None, e


def _es_ip(servidor):
    try:
        ipaddress.ip_address(servidor)
    except ValueError:
        return False
    return True


def _consejo_certificado(error, servidor, informe):
    codigo = error.verify_code
    nombres = ", ".join(informe.certificados[0]["nombres"]) if informe.certificados else ""
    if codigo in (62, 64):  # nombre o IP que no coinciden
        que = "Usa en la configuración uno de los nombres del certificado"
        return f"{que}: {nombres}." if nombres else (
            "El certificado no indica ningún nombre: pide que lo emitan de nuevo con uno."
        )  # fmt: skip
    if codigo in (9, 10):
        return "Revisa las fechas del certificado y la hora de este equipo."
    if codigo in (18, 19, 20, 21):
        return (
            "No se confía en quien emite el certificado. Pide a sistemas el certificado raíz de "
            "la CA, y los intermedios si faltan, y pégalos en «certificado de la CA». No des por "
            "bueno el que presenta el servidor sin confirmar su huella con ellos."
        )
    return "Consulta a sistemas con los datos de los certificados."


def _tls(informe, abrir, servidor, crear_contexto, estricto):
    try:
        informe.certificados = _cadena(abrir, servidor)
    except ssl.SSLError as e:
        informe.anotar("TLS", False, causa(e))
        informe.consejos.append(
            "Puede que el servidor no use TLS en ese puerto (http en lugar de https), o que "
            "exija otra versión."
        )
        return False
    version, error = _verificar(abrir, servidor, crear_contexto(estricto))
    if error is None:
        informe.anotar("Certificado", True, f"válido, {version}")
        return True
    informe.anotar("Certificado", False, f"no válido: {error.verify_message}")
    if estricto and _verificar(abrir, servidor, crear_contexto(False))[1] is None:
        informe.consejos.append(
            "Solo falla la comprobación estricta: la CA es válida, pero le faltan atributos. Lo "
            "mejor es que la emitan de nuevo; entretanto, puedes desmarcar esa comprobación."
        )
    else:
        informe.consejos.append(_consejo_certificado(error, servidor, informe))
    return False


# --- Diagnóstico


def _resolver(informe, servidor, puerto):
    try:
        ips = sorted(
            {a[4][0] for a in socket.getaddrinfo(servidor, puerto, type=socket.SOCK_STREAM)}
        )
    except (OSError, UnicodeError):
        informe.anotar("Nombre", False, f"no se encuentra {servidor}")
        informe.consejos.append("Comprueba el nombre y el DNS de los contenedores.")
        return False
    if not _es_ip(servidor):
        informe.anotar("Nombre", True, ", ".join(ips))
    if servidor == "localhost" or any(
        ipaddress.ip_address(i.split("%")[0]).is_loopback for i in ips
    ):
        informe.consejos.append(
            "Apunta a este mismo equipo: dentro de un contenedor, «localhost» es el propio "
            "contenedor, no el servidor donde se ejecuta."
        )
    return True


def _conectar(informe, abrir, nombre):
    try:
        abrir().close()
    except (Fallo, OSError) as e:
        informe.anotar(nombre, False, str(e) if isinstance(e, Fallo) else causa(e))
        return False
    informe.anotar(nombre, True, "conecta")
    return True


def diagnosticar_url(url, proxy, crear_contexto, estricto, pedir=None):
    """Diagnóstico de una URL. `proxy` vacío es conexión directa.

    `crear_contexto(estricto)` da el contexto TLS configurado. `pedir()` hace una petición sin
    clave y devuelve el código HTTP.
    """
    crear_contexto(estricto)  # si la CA no es válida, mejor saberlo antes de conectar
    informe = Informe()
    partes = urlsplit(url)
    servidor, tls = partes.hostname, partes.scheme == "https"
    puerto = partes.port or (443 if tls else 80)

    def directo():
        return socket.create_connection((servidor, puerto), TIEMPO)

    if proxy:
        informe.anotar("Proxy", True, f"se usa {sin_credenciales(proxy)}")

        def abrir():
            return _por_proxy(proxy, servidor, puerto, tls)

        if not _conectar(informe, abrir, "Conexión por el proxy"):
            informe.consejos.append(
                "Comprueba la dirección del proxy y que permita ese destino. Si el servidor es "
                "interno, quizá no deba pasar por él."
            )
            return informe
    else:
        abrir = directo
        if not _resolver(informe, servidor, puerto):
            return informe
        if not _conectar(informe, abrir, "Conexión"):
            informe.consejos.append(
                "Comprueba el puerto y el cortafuegos, y si hay que pasar por un proxy."
            )
            return informe
    try:
        bien = _tls(informe, abrir, servidor, crear_contexto, estricto) if tls else True
    except (Fallo, OSError) as e:
        informe.anotar("TLS", False, str(e) if isinstance(e, Fallo) else causa(e))
        return informe
    if not tls:
        informe.anotar("Cifrado", True, "http: los datos viajan sin cifrar")
    elif proxy:
        _interceptado(informe, directo, servidor)
    if bien and pedir:
        try:
            informe.anotar("Petición sin clave", True, f"responde HTTP {pedir()}")
        except Exception as e:  # la biblioteca lanza errores muy variados
            informe.anotar("Petición sin clave", False, causa(e))
    return informe


def _interceptado(informe, directo, servidor):
    """Si el certificado por el proxy y sin él son distintos, el proxy descifra el tráfico."""
    try:
        propio = _cadena(directo, servidor)[0]["huella"]
    except (OSError, IndexError):
        return  # sin proxy no se llega: no se puede comparar
    if informe.certificados and informe.certificados[0]["huella"] != propio:
        informe.consejos.append(
            "El proxy presenta un certificado distinto al del servidor: descifra el tráfico. "
            "Consúltalo con sistemas; si es lo previsto, hace falta la CA del proxy."
        )


def diagnosticar_ldap(servidor, puerto, cifrado, crear_contexto):
    """`cifrado`: "ldaps", "starttls" o "ninguno"."""
    starttls, tls = cifrado == "starttls", cifrado != "ninguno"
    if tls:
        crear_contexto(False)
    informe = Informe()
    if not _resolver(informe, servidor, puerto):
        return informe

    def abrir():
        s = socket.create_connection((servidor, puerto), TIEMPO)
        try:
            if starttls:
                _starttls(s)
        except BaseException:
            s.close()
            raise
        return s

    if not _conectar(informe, abrir, "Conexión con StartTLS" if starttls else "Conexión"):
        informe.consejos.append(
            "Comprueba el puerto (636 para LDAPS, 389 para StartTLS o sin cifrar) y el cortafuegos."
        )
        return informe
    if not tls:
        informe.anotar("Cifrado", True, "sin cifrar: las contraseñas viajan en claro")
        informe.consejos.append(
            "La conexión no va cifrada. Si el servidor exige cifrado o firma, al entrar dará "
            "error: entonces hay que usar LDAPS o StartTLS."
        )
        return informe
    try:
        # OpenLDAP no aplica la comprobación estricta de Python.
        _tls(informe, abrir, servidor, crear_contexto, False)
    except (Fallo, OSError) as e:
        informe.anotar("TLS", False, str(e) if isinstance(e, Fallo) else causa(e))
    return informe


def _starttls(s):
    s.sendall(STARTTLS)
    datos = s.recv(4096)
    # LDAPMessage con un ExtendedResponse (0x78) cuyo resultado (ENUMERATED) sea 0.
    inicio = datos.find(b"\x78")
    if not datos.startswith(b"\x30") or inicio < 0 or b"\x0a\x01\x00" not in datos[inicio:]:
        raise Fallo("el servidor no admite StartTLS en ese puerto")
