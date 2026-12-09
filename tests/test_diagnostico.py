import datetime
import ipaddress
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from config import diagnostico, tls
from configuracion import llm
from configuracion.models import ConfigLLM
from cuentas.directorio import Directorio
from cuentas.models import ConfigLDAP

pytestmark = pytest.mark.django_db
SECRETO = "sk-clave-secreta"


def nombre(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


class CA:
    """CA de pruebas. Sin `estricta` le faltan los atributos que exige Python 3.13."""

    def __init__(self, cn="CA de pruebas", estricta=True):
        self.clave = ec.generate_private_key(ec.SECP256R1())
        self.nombre, self.estricta = nombre(cn), estricta
        self.cert = self._crear(self.nombre, self.clave.public_key(), ca=True)
        self.pem = self.cert.public_bytes(serialization.Encoding.PEM).decode()

    def _crear(self, sujeto, publica, ca=False, san=(), dias=1):
        ahora = datetime.datetime.now(datetime.UTC)
        b = (
            x509.CertificateBuilder()
            .subject_name(sujeto)
            .issuer_name(self.nombre)
            .public_key(publica)
            .serial_number(x509.random_serial_number())
            .not_valid_before(ahora - datetime.timedelta(days=10))
            .not_valid_after(ahora + datetime.timedelta(days=dias))
            # Sin marcar como crítica incumple la comprobación estricta.
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), ca and self.estricta)
        )
        if san:
            b = b.add_extension(x509.SubjectAlternativeName(list(san)), False)
        if self.estricta:
            propia = self.clave.public_key()
            b = (
                b.add_extension(x509.SubjectKeyIdentifier.from_public_key(publica), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(propia), False)
                .add_extension(
                    x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), True
                )
            )
        return b.sign(self.clave, hashes.SHA256())

    def servidor(self, ruta, san=("ip",), dias=1, cn="servidor"):
        clave = ec.generate_private_key(ec.SECP256R1())
        nombres = [
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")) if n == "ip" else x509.DNSName(n)
            for n in san
        ]
        cert = self._crear(nombre(cn), clave.public_key(), san=nombres, dias=dias)
        fichero = ruta / f"{cert.serial_number}.pem"
        fichero.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + clave.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(fichero)
        return c


class Web:
    def __init__(self, contexto=None):
        self.peticiones = []
        yo = self

        class M(BaseHTTPRequestHandler):
            def do_GET(self):
                yo.peticiones.append((self.path, dict(self.headers)))
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        class S(ThreadingHTTPServer):
            def get_request(self):
                s, d = super().get_request()
                if contexto:
                    s.settimeout(5)
                    s = contexto.wrap_socket(s, server_side=True, do_handshake_on_connect=False)
                return s, d

            def handle_error(self, *a):
                pass

        self.http = S(("127.0.0.1", 0), M)
        self.puerto = self.http.server_port
        self.url = f"{'https' if contexto else 'http'}://127.0.0.1:{self.puerto}/v1"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()


class Proxy:
    """Proxy CONNECT. `desvio` lo lleva a otro puerto, como un proxy que intercepta."""

    def __init__(self, respuesta=b"HTTP/1.1 200 OK\r\n\r\n", desvio=None):
        self.ordenes, self.respuesta, self.desvio = [], respuesta, desvio
        self.s = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.s.getsockname()[1]}"
        threading.Thread(target=self._escuchar, daemon=True).start()

    def _escuchar(self):
        while True:
            c, _ = self.s.accept()
            threading.Thread(target=self._atender, args=(c,), daemon=True).start()

    def _atender(self, c):
        datos = b""
        while b"\r\n\r\n" not in datos:
            trozo = c.recv(4096)
            if not trozo:
                return c.close()
            datos += trozo
        self.ordenes.append(datos.decode())
        c.sendall(self.respuesta)
        if b" 200 " not in self.respuesta:
            return c.close()
        puerto = self.desvio or int(datos.split(b" ")[1].rsplit(b":", 1)[1])
        o = socket.create_connection(("127.0.0.1", puerto))

        def copiar(a, b):
            try:
                while d := a.recv(65536):
                    b.sendall(d)
            except OSError:
                pass
            finally:
                for x in (a, b):
                    try:
                        x.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        threading.Thread(target=copiar, args=(o, c), daemon=True).start()
        copiar(c, o)


@pytest.fixture
def ca():
    return CA()


@pytest.fixture
def web(ca, tmp_path):
    return Web(ca.servidor(tmp_path))


@pytest.fixture(autouse=True)
def sin_proxy(monkeypatch):
    for v in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(v, raising=False)
        monkeypatch.delenv(v.upper(), raising=False)


def config(url, **otros):
    datos = {"proxy_modo": "ninguno", "tiempo_maximo": 5, "modelo": "m"} | otros
    c = ConfigLLM(pk=1, url=url, **datos)
    c.clave = SECRETO
    return c


def pasos(informe):
    return {p.nombre: (p.bien, p.texto) for p in informe.pasos}


def ver(url, **otros):
    informe = llm.diagnosticar(config(url, **otros))
    return pasos(informe), informe


# --- Certificados


def test_todo_bien(web, ca):
    p, i = ver(web.url, ca_pem=ca.pem)
    assert i.bien and p["Certificado"][1].startswith("válido, TLSv1")
    assert p["Petición sin clave"] == (True, "responde HTTP 401")
    c = i.certificados[0]
    assert "CN=CA de pruebas" in c["emisor"] and c["nombres"] == ["127.0.0.1"]
    assert len(c["huella"]) == 95 and not [x for x in i.consejos if "mismo equipo" not in x]


def test_no_se_envia_la_clave(web, ca):
    ver(web.url, ca_pem=ca.pem)
    ((ruta, cabeceras),) = web.peticiones
    assert ruta == "/v1/models" and SECRETO not in str(cabeceras)
    assert "Authorization" not in cabeceras


def test_ca_desconocida(web):
    p, i = ver(web.url)
    assert not p["Certificado"][0] and "No se confía en quien emite" in " ".join(i.consejos)
    assert i.certificados and "Petición sin clave" not in p and web.peticiones == []


def test_caducado(ca, tmp_path):
    p, i = ver(Web(ca.servidor(tmp_path, dias=-1)).url, ca_pem=ca.pem)
    assert "expired" in p["Certificado"][1] and "fechas" in " ".join(i.consejos)


@pytest.mark.parametrize(
    ("san", "consejo"), [(["llm.interno.test"], "llm.interno.test"), ([], "ningún nombre")]
)
def test_de_otro_nombre(ca, tmp_path, san, consejo):
    p, i = ver(Web(ca.servidor(tmp_path, san=san)).url, ca_pem=ca.pem)
    assert not p["Certificado"][0] and consejo in " ".join(i.consejos)


def test_ca_sin_atributos_estrictos(tmp_path):
    ca = CA(estricta=False)
    w = Web(ca.servidor(tmp_path))
    p, i = ver(w.url, ca_pem=ca.pem)
    assert not p["Certificado"][0] and "comprobación estricta" in " ".join(i.consejos)
    p, i = ver(w.url, ca_pem=ca.pem, tls_estricto=False)
    assert i.bien


def test_relajar_no_desactiva_la_comprobacion(ca, tmp_path):
    for c in (
        ca.servidor(tmp_path, dias=-1), ca.servidor(tmp_path, san=["x.test"]),
        CA("otra").servidor(tmp_path),
    ):  # fmt: skip
        w = Web(c)
        p, _ = ver(w.url, ca_pem=ca.pem, tls_estricto=False)
        assert not p["Certificado"][0]
        with pytest.raises(llm.LLMNoDisponible, match="certificado"):
            llm.probar(config(w.url, ca_pem=ca.pem, tls_estricto=False))
        assert w.peticiones == []


@pytest.mark.parametrize("estricto", [True, False])
@pytest.mark.parametrize("sistema", [True, False])
def test_el_contexto_siempre_comprueba(ca, sistema, estricto):
    for pem in ("", ca.pem):
        c = tls.contexto(pem, sistema, estricto)
        assert c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname
        assert bool(c.verify_flags & ssl.VERIFY_X509_STRICT) is estricto


def test_la_ca_se_suma_o_sustituye(ca):
    sujetos = [c["subject"] for c in tls.contexto(ca.pem, False).get_ca_certs()]
    assert sujetos == [((("commonName", "CA de pruebas"),),)]
    # Las del sistema pueden cargarse bajo demanda: basta con que la propia se añada.
    sistema = tls.contexto().cert_store_stats()["x509"]
    assert tls.contexto(ca.pem, True).cert_store_stats()["x509"] == sistema + 1


def test_pem_completo(ca, tmp_path, monkeypatch):
    (tmp_path / "ca").write_text("SISTEMA")
    monkeypatch.setattr(tls, "CA_SISTEMA", [None, "/no/existe", str(tmp_path / "ca")])
    assert tls.pem_completo(ca.pem, False) == ca.pem
    assert tls.pem_completo(ca.pem, True) == f"{ca.pem.strip()}\nSISTEMA"
    monkeypatch.setattr(tls, "CA_SISTEMA", [])
    assert tls.pem_completo(ca.pem, True) == ca.pem


def test_ca_sumada_de_extremo_a_extremo(web, ca):
    for sistema in (True, False):
        assert ver(web.url, ca_pem=ca.pem, ca_sistema=sistema)[1].bien


# --- Red


def test_nombre_inexistente():
    p, i = ver("https://no-existe.invalid/v1")
    assert not p["Nombre"][0] and not i.certificados and len(p) == 1


def test_puerto_cerrado():
    p, _ = ver("https://127.0.0.1:1/v1")
    assert p == {"Conexión": (False, "el servidor rechaza la conexión")}


def test_no_contesta(monkeypatch):
    monkeypatch.setattr(diagnostico, "TIEMPO", 0.5)
    with socket.create_server(("127.0.0.1", 0)) as s:
        p, _ = ver(f"https://127.0.0.1:{s.getsockname()[1]}/v1")
    assert p["TLS"] == (False, "no responde a tiempo")


def test_http_en_lugar_de_https():
    w = Web()
    p, i = ver(w.url.replace("http:", "https:"))
    assert not p["TLS"][0] and "http en lugar de https" in " ".join(i.consejos)


def test_por_http_avisa():
    p, i = ver(Web().url)
    assert i.bien and "sin cifrar" in p["Cifrado"][1]


@pytest.mark.parametrize("url", ["http://localhost:1/v1", "http://127.0.0.1:1/v1"])
def test_avisa_de_localhost(url):
    assert "propio contenedor" in " ".join(ver(url)[1].consejos)


# --- Proxy


def test_por_un_proxy(web, ca):
    proxy = Proxy()
    p, i = ver(web.url, ca_pem=ca.pem, proxy_modo="propio", proxy_url=proxy.url)
    assert i.bien and proxy.url in p["Proxy"][1]
    assert proxy.ordenes[0].startswith(f"CONNECT 127.0.0.1:{web.puerto} HTTP/1.1")
    assert SECRETO not in str(proxy.ordenes) and i.consejos == []


def test_las_llamadas_pasan_por_el_proxy_indicado(web, ca):
    proxy = Proxy()
    with pytest.raises(llm.LLMNoDisponible):
        llm.probar(config(web.url, ca_pem=ca.pem, proxy_modo="propio", proxy_url=proxy.url))
    assert len(proxy.ordenes) == 1 and SECRETO not in str(proxy.ordenes)


@pytest.mark.parametrize(
    ("respuesta", "texto"),
    [(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n", "407"),
     (b"HTTP/1.1 403 Forbidden\r\n\r\n", "403"), (b"basura\r\n\r\n", "inesperado"),
     (b"", "cerrado")],
)  # fmt: skip
def test_el_proxy_rechaza(web, respuesta, texto):
    p, i = ver(web.url, proxy_modo="propio", proxy_url=Proxy(respuesta).url)
    bien, detalle = p["Conexión por el proxy"]
    assert not bien and texto in detalle and "proxy" in " ".join(i.consejos)


def test_proxy_caido(web):
    p, _ = ver(web.url, proxy_modo="propio", proxy_url="http://127.0.0.1:1")
    assert p["Conexión por el proxy"] == (False, "el servidor rechaza la conexión")


def test_proxy_que_intercepta(web, ca, tmp_path):
    intruso = CA("Proxy corporativo")
    proxy = Proxy(desvio=Web(intruso.servidor(tmp_path)).puerto)
    p, i = ver(web.url, ca_pem=ca.pem, proxy_modo="propio", proxy_url=proxy.url)
    assert not p["Certificado"][0] and "descifra el tráfico" in " ".join(i.consejos)
    assert "Proxy corporativo" in i.certificados[0]["emisor"]
    # Con su CA es válido, pero se sigue avisando.
    p, i = ver(web.url, ca_pem=intruso.pem, proxy_modo="propio", proxy_url=proxy.url)
    assert p["Certificado"][0] and "descifra el tráfico" in " ".join(i.consejos)


@pytest.mark.parametrize("modo", ["entorno", "ninguno", "propio"])
def test_que_proxy_se_usa(web, ca, monkeypatch, modo):
    entorno, propio = Proxy(), Proxy()
    monkeypatch.setenv("HTTPS_PROXY", entorno.url)
    c = config(web.url, ca_pem=ca.pem, proxy_modo=modo, proxy_url=propio.url)
    assert c.proxy() == {"entorno": entorno.url, "ninguno": "", "propio": propio.url}[modo]
    llm.diagnosticar(c)
    with pytest.raises(llm.LLMNoDisponible):
        llm.probar(c)
    assert bool(entorno.ordenes) is (modo == "entorno")
    assert bool(propio.ordenes) is (modo == "propio")


def test_excepciones_del_entorno(web, ca, monkeypatch):
    proxy = Proxy()
    monkeypatch.setenv("HTTPS_PROXY", proxy.url)
    monkeypatch.setenv("NO_PROXY", "db,127.0.0.1")
    c = config(web.url, ca_pem=ca.pem, proxy_modo="entorno")
    p = pasos(llm.diagnosticar(c))
    assert "Proxy" not in p and p["Petición sin clave"][0] and proxy.ordenes == []


def test_credenciales_del_proxy_del_entorno(web, ca, monkeypatch):
    proxy = Proxy()
    monkeypatch.setenv("HTTPS_PROXY", proxy.url.replace("//", "//ana:cl%40ve@"))
    _, i = ver(web.url, ca_pem=ca.pem, proxy_modo="entorno")
    assert "Proxy-Authorization: Basic YW5hOmNsQHZl" in proxy.ordenes[0]
    assert "ana" not in str(i) and "cl%40ve" not in str(i)


# --- Mensajes


@pytest.mark.parametrize(
    ("url", "texto"),
    [("https://no-existe.invalid/v1", "no se encuentra el nombre"),
     ("http://127.0.0.1:1/v1", "rechaza la conexión")],
)  # fmt: skip
def test_probar_explica_la_causa(url, texto):
    with pytest.raises(llm.LLMNoDisponible, match=texto):
        llm.probar(config(url))


def test_probar_explica_el_certificado(web):
    with pytest.raises(llm.LLMNoDisponible, match="certificado del servidor no es válido"):
        llm.probar(config(web.url))


def test_probar_explica_el_proxy(web, ca):
    c = config(
        web.url, ca_pem=ca.pem, proxy_modo="propio",
        proxy_url=Proxy(b"HTTP/1.1 407 Autentiquese\r\n\r\n").url,
    )  # fmt: skip
    with pytest.raises(llm.LLMNoDisponible, match="proxy"):
        llm.probar(c)


def test_causa_desconocida_y_ciclos():
    a, b = RuntimeError("detalle interno"), RuntimeError()
    a.__cause__, b.__cause__ = b, a
    assert diagnostico.causa(a) == "causa desconocida"


# --- Pantallas


def formulario(url, **cambios):
    return {
        "url": url, "ca_pem": "", "ca_sistema": "on", "tls_estricto": "on", "modelo": "m",
        "proxy_modo": "ninguno", "proxy_url": "", "formato": "esquema", "max_caracteres": 40000,
        "max_salida": 4000, "vision": "nunca", "max_imagenes": 5, "lado_imagen": 1500,
        "tiempo_maximo": 5, "concurrencia": 2,
    } | cambios  # fmt: skip


def test_diagnosticar_sin_clave_y_sin_guardar(admin, web, ca):
    r = admin.post("/admin/llm/", formulario(web.url, ca_pem=ca.pem, diagnosticar=""))
    r = r.content.decode()
    assert "responde HTTP 401" in r and "CN=CA de pruebas" in r
    assert ConfigLLM.actual() is None


def test_diagnosticar_otro_destino_no_usa_la_clave_guardada(admin, web, ca):
    config("http://127.0.0.1:1/v1").save()
    r = admin.post("/admin/llm/", formulario(web.url, ca_pem=ca.pem, diagnosticar=""))
    assert "responde HTTP 401" in r.content.decode()
    assert SECRETO not in str(web.peticiones) and ConfigLLM.actual().url.endswith(":1/v1")


@pytest.mark.parametrize("ruta", ["llm", "ldap"])
@pytest.mark.parametrize(
    "pem", ["no", "ñandú", "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----"]
)
def test_ca_que_no_es_un_certificado(admin, config_ldap, web, ruta, pem):
    datos = formulario(web.url) | {
        "servidor": "127.0.0.1", "puerto": web.puerto, "cifrado": "ldaps", "base_dn": "x",
        "usuario_enlace": "x", "grupo_gestores": "x", "grupo_admins": "x", "ca_pem": pem,
    }  # fmt: skip
    r = admin.post(f"/admin/{ruta}/", datos | {"diagnosticar": ""})
    assert "El certificado de la CA no es válido" in r.content.decode()
    if ruta == "llm":
        r = admin.post("/admin/llm/", datos | {"clave": "x", "probar": ""})
        assert r.status_code == 200 and web.peticiones == []


def test_se_muestra_escapado(admin, ca, tmp_path):
    w = Web(ca.servidor(tmp_path, san=["<script>x</script>"], cn="<script>y</script>"))
    r = admin.post("/admin/llm/", formulario(w.url, diagnosticar="")).content.decode()
    assert (
        "<script>x" not in r
        and "<script>y" not in r
        and "&lt;script\\&gt;y" in r
        and "&lt;script&gt;x" in r
    )


@pytest.mark.parametrize(
    "cambio",
    [{"ca_sistema": ""}, {"tls_estricto": ""}, {"proxy_modo": "entorno"},
     {"proxy_modo": "propio", "proxy_url": "http://malo.test:8080"}],
)  # fmt: skip
@pytest.mark.parametrize("boton", ["guardar", "probar"])
def test_cambiar_la_conexion_exige_la_clave(admin, web, cambio, boton):
    config(web.url).save()
    r = admin.post("/admin/llm/", formulario(web.url, clave="", **cambio, **{boton: ""}))
    assert "hay que volver a escribir la contraseña" in r.content.decode() and web.peticiones == []


@pytest.mark.parametrize(
    "proxy", ["", "proxy:8080", "https://p:1", "http://u:c@p:1", "http://p:1/x", "http://p q",
              "http://p:99999", "socks5://p"]
)  # fmt: skip
def test_proxy_no_valido(admin, proxy):
    datos = formulario("https://x", proxy_modo="propio", proxy_url=proxy, clave="x", guardar="")
    assert "errorlist" in admin.post("/admin/llm/", datos).content.decode()
    assert ConfigLLM.actual() is None


def test_lo_ya_configurado_no_cambia():
    """Con una CA propia, antes solo valía esa."""
    from importlib import import_module

    for app, modulo in (("configuracion", "0006_conexion"), ("cuentas", "0004_conexion")):
        ops = import_module(f"{app}.migrations.{modulo}").Migration.operations
        defecto = [o.field.default for o in ops if getattr(o, "name", "") == "ca_sistema"]
        assert defecto == [False, True]


# --- LDAP


def ldap(puerto, cifrado, ca_pem="", **otros):
    return ConfigLDAP(servidor="127.0.0.1", puerto=puerto, cifrado=cifrado, ca_pem=ca_pem, **otros)


def test_ldaps_sin_ad(ca, tmp_path):
    w = Web(ca.servidor(tmp_path))
    assert Directorio(ldap(w.puerto, "ldaps", ca.pem)).diagnosticar().bien
    i = Directorio(ldap(w.puerto, "ldaps")).diagnosticar()
    assert not i.bien and i.certificados


@pytest.mark.parametrize("respuesta", [b"HTTP/1.1 400\r\n\r\n", b"", b"\x30\x0c\x78\x0a\x01\x34"])
def test_starttls_no_admitido(respuesta):
    with socket.create_server(("127.0.0.1", 0)) as s:

        def atender():
            c, _ = s.accept()
            c.recv(4096)
            c.sendall(respuesta)
            c.close()

        threading.Thread(target=atender, daemon=True).start()
        i = Directorio(ldap(s.getsockname()[1], "starttls")).diagnosticar()
    assert "no admite StartTLS" in pasos(i)["Conexión con StartTLS"][1]


@pytest.mark.ad
@pytest.mark.parametrize("cifrado", ["ldaps", "starttls"])
def test_contra_el_ad_de_pruebas(config_ldap, cifrado):
    config_ldap.cifrado = cifrado
    if cifrado == "starttls":
        config_ldap.puerto = 3890
    i = Directorio(config_ldap).diagnosticar()
    assert i.bien and "CN=CA pruebas" in i.certificados[0]["emisor"]
    config_ldap.ca_pem = ""
    i = Directorio(config_ldap).diagnosticar()
    assert not i.bien and "No se confía" in " ".join(i.consejos)


@pytest.mark.ad
@pytest.mark.parametrize("sistema", [True, False])
def test_entrar_con_la_ca_sumada(config_ldap, sistema):
    from .conftest import CLAVE

    config_ldap.ca_sistema = sistema
    assert Directorio(config_ldap).autenticar("gestor", CLAVE).rol == "gestor"


@pytest.mark.ad
def test_pantalla_ldap(admin, config_ldap):
    datos = {
        "servidor": "127.0.0.1", "puerto": config_ldap.puerto, "cifrado": "ldaps", "ca_pem": "",
        "base_dn": "x", "usuario_enlace": "x", "grupo_gestores": "x", "grupo_admins": "x",
        "tiempo_maximo": 5, "diagnosticar": "",
    }  # fmt: skip
    r = admin.post("/admin/ldap/", datos).content.decode()
    assert "CN=CA pruebas" in r and "No se confía" in r
    config_ldap.refresh_from_db()
    assert config_ldap.ca_pem


def test_la_ca_se_comprueba_aunque_no_haya_conexion():
    with pytest.raises(tls.CANoValida):
        ver("https://no-existe.invalid/v1", ca_pem="no")
    with pytest.raises(tls.CANoValida):
        Directorio(ldap(1, "ldaps", "no")).diagnosticar()
