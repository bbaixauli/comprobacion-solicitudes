"""El LLM se simula con un servidor HTTP real para probar también la capa de red."""

import datetime
import ipaddress
import json
import logging
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.db import IntegrityError, connection

from configuracion import llm
from configuracion.models import ConfigLLM

pytestmark = pytest.mark.django_db
SECRETO = "sk-clave-secreta"
BUENA = {
    "id": "1", "object": "chat.completion", "created": 1, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": "OK"}}],
}  # fmt: skip


def respuesta(contenido, fin="stop"):
    if not isinstance(contenido, str):
        contenido = json.dumps(contenido)
    mensaje = {"role": "assistant", "content": contenido}
    return BUENA | {
        "choices": [{"index": 0, "finish_reason": fin, "message": mensaje}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    }


class Servidor:
    def __init__(self, tls=None):
        self.codigo, self.cuerpo, self.espera, self.cabeceras = 200, json.dumps(BUENA), 0, {}
        self.peticiones = []
        # Función (cuerpo de la petición) -> texto, dict JSON o (código, texto).
        self.responder = None
        self.info = None
        yo = self

        class Manejador(BaseHTTPRequestHandler):
            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
                yo.peticiones.append((self.path, self.headers["Authorization"], json.loads(cuerpo)))
                time.sleep(yo.espera)
                codigo, datos = yo.codigo, yo.cuerpo.encode()
                if yo.responder:
                    r = yo.responder(json.loads(cuerpo))
                    if isinstance(r, tuple):
                        codigo, datos = r[0], r[1].encode()
                    else:
                        datos = json.dumps(respuesta(r)).encode()
                self.send_response(codigo)
                for k, v in ({"Content-Type": "application/json"} | yo.cabeceras).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                try:
                    self.wfile.write(datos)
                except OSError:
                    pass

            def do_GET(self):
                datos = json.dumps(yo.info).encode()
                self.send_response(200 if yo.info else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        esquema = "http"
        if tls:
            self.http.socket = tls.wrap_socket(self.http.socket, server_side=True)
            esquema = "https"
        self.url = f"{esquema}://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def servidor():
    s = Servidor()
    yield s
    s.http.shutdown()
    s.http.server_close()


@pytest.fixture
def config(servidor):
    c = ConfigLLM(pk=1, url=servidor.url, modelo="m", tiempo_maximo=2)
    c.clave = SECRETO
    return c


def test_exito(config, servidor):
    assert llm.probar(config).startswith("Conexión correcta")
    ruta, autorizacion, cuerpo = servidor.peticiones[0]
    assert ruta == "/v1/chat/completions"
    assert autorizacion == f"Bearer {SECRETO}"
    assert cuerpo["model"] == "m"


@pytest.mark.parametrize(
    ("codigo", "mensaje"),
    [(401, "Clave incorrecta"), (403, "Clave incorrecta"), (404, "rechaza la petición"),
     (400, "rechaza la petición"), (429, "saturado"), (500, "HTTP 500"), (503, "HTTP 503")],
)  # fmt: skip
def test_errores_http(config, servidor, codigo, mensaje):
    servidor.codigo, servidor.cuerpo = codigo, json.dumps({"error": {"message": f"eco {SECRETO}"}})
    with pytest.raises(llm.LLMNoDisponible, match=mensaje) as e:
        llm.probar(config)
    assert SECRETO not in str(e.value)
    assert len(servidor.peticiones) == 1


@pytest.mark.parametrize(
    "cuerpo", ["<html>portal</html>", "{}", '{"choices": []}', "[]", "", "nulo"]
)
@pytest.mark.parametrize("tipo", ["application/json", "text/html"])
def test_respuesta_inesperada(config, servidor, cuerpo, tipo):
    servidor.cuerpo, servidor.cabeceras = cuerpo, {"Content-Type": tipo}
    with pytest.raises(llm.LLMNoDisponible, match="formato esperado"):
        llm.probar(config)


def test_tiempo_agotado(config, servidor):
    servidor.espera, config.tiempo_maximo = 4, 1
    inicio = time.monotonic()
    with pytest.raises(llm.LLMNoDisponible, match="a tiempo"):
        llm.probar(config)
    assert time.monotonic() - inicio < 3


def test_servidor_caido(config):
    config.url = "http://127.0.0.1:1/v1"
    with pytest.raises(llm.LLMNoDisponible, match="No se puede conectar"):
        llm.probar(config)


def test_no_sigue_redirecciones(config, servidor):
    otro = Servidor()
    servidor.codigo, servidor.cabeceras = 307, {"Location": f"{otro.url}/chat/completions"}
    with pytest.raises(llm.LLMNoDisponible, match="redirige"):
        llm.probar(config)
    assert otro.peticiones == []
    otro.http.shutdown()
    otro.http.server_close()


@pytest.mark.parametrize("pem", ["no es un certificado", "-----BEGIN CERTIFICATE-----\nx\n"])
def test_ca_invalida(config, pem):
    config.ca_pem = pem
    with pytest.raises(llm.LLMNoDisponible):
        llm.probar(config)


def test_otra_clave_maestra(config, settings):
    settings.CLAVE_MAESTRA = Fernet.generate_key()
    with pytest.raises(llm.LLMNoDisponible, match="CLAVE_MAESTRA"):
        llm.probar(config)


# --- Pantalla


def formulario(servidor, **cambios):
    return {
        "url": servidor.url, "clave": SECRETO, "ca_pem": "", "modelo": "m",
        "proxy_modo": "entorno", "tiempo_maximo": 5,
        "concurrencia": 2, "formato": "esquema", "vision": "nunca",
        "max_imagenes": 5, "lado_imagen": 1500,
        "max_caracteres": 40000, "max_salida": 4000,
    } | cambios  # fmt: skip


def test_guardar_y_no_mostrar_la_clave(admin, servidor, caplog):
    caplog.set_level(logging.DEBUG)
    r = admin.post("/admin/llm/", formulario(servidor, guardar=""), follow=True)
    assert "Configuración guardada" in r.content.decode()
    assert SECRETO not in r.content.decode()
    with connection.cursor() as c:
        c.execute("SELECT * FROM configuracion_configllm")
        assert SECRETO not in str(c.fetchall())
    assert ConfigLLM.actual().clave == SECRETO
    assert SECRETO not in caplog.text


def test_probar_no_guarda_ni_registra_la_clave(admin, servidor, caplog):
    caplog.set_level(logging.DEBUG)
    r = admin.post("/admin/llm/", formulario(servidor, probar=""))
    assert "Conexión correcta" in r.content.decode()
    assert ConfigLLM.actual() is None
    assert SECRETO not in caplog.text + r.content.decode()


def test_clave_vacia_conserva_la_anterior(admin, servidor):
    admin.post("/admin/llm/", formulario(servidor, guardar=""))
    admin.post("/admin/llm/", formulario(servidor, guardar="", clave="", modelo="nuevo"))
    c = ConfigLLM.actual()
    assert (c.clave, c.modelo) == (SECRETO, "nuevo")


@pytest.mark.parametrize("boton", ["guardar", "probar"])
def test_cambiar_la_url_exige_reescribir_la_clave(admin, servidor, boton):
    admin.post("/admin/llm/", formulario(servidor, guardar=""))
    otro = Servidor()
    r = admin.post("/admin/llm/", formulario(otro, clave="", **{boton: ""}))
    assert "hay que volver a escribir la contraseña" in r.content.decode()
    assert otro.peticiones == []
    assert ConfigLLM.actual().url == servidor.url
    otro.http.shutdown()
    otro.http.server_close()


@pytest.mark.parametrize(
    "cambio",
    [{"url": "ftp://x/v1"}, {"url": "file:///etc/passwd"},
     {"url": "http://"}, {"url": "http://u:p@x/v1"},
     {"url": "http://x/v1?a=1"},
     {"url": "http://x:99999/"}, {"url": "http://x y/"}, {"url": "servidor"}, {"clave": ""},
     {"modelo": ""}, {"tiempo_maximo": 0}, {"concurrencia": 0}, {"concurrencia": 51},
     {"formato": "raro"}, {"max_caracteres": 10}, {"max_salida": 0}],
)  # fmt: skip
def test_valores_invalidos(admin, servidor, cambio):
    r = admin.post("/admin/llm/", formulario(servidor, guardar="", **cambio))
    assert "errorlist" in r.content.decode()
    assert ConfigLLM.actual() is None


def test_configuracion_unica(config):
    config.save()
    with pytest.raises(IntegrityError):
        ConfigLLM.objects.create(pk=2, url="x", modelo="m", clave_cifrada="x")


@pytest.mark.parametrize("url", ["http://litellm:4000", "https://10.0.0.1/v1", "https://[::1]/v1"])
def test_url_interna_admitida(admin, servidor, url):
    admin.post("/admin/llm/", formulario(servidor, guardar="", url=url))
    assert ConfigLLM.actual().url == url


# --- TLS


def certificado(tmp_path):
    ahora = datetime.datetime.now(datetime.UTC)
    clave = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CA de pruebas")])
    ip = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
    uso = x509.KeyUsage(True, False, False, False, False, True, True, False, False)
    publica = clave.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(nombre)
        .issuer_name(nombre)
        .public_key(publica)
        .serial_number(1)
        .not_valid_before(ahora - datetime.timedelta(days=1))
        .not_valid_after(ahora + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([ip]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(publica), False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(publica), False)
        .add_extension(uso, True)
        .sign(clave, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    privada = clave.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    ruta = tmp_path / "servidor.pem"
    ruta.write_bytes(pem + privada)
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.load_cert_chain(ruta)
    return contexto, pem.decode()


def test_tls_con_ca_propia(config, tmp_path):
    contexto, ca = certificado(tmp_path)
    s = Servidor(contexto)
    try:
        config.url = s.url
        with pytest.raises(llm.LLMNoDisponible, match="certificado"):
            llm.probar(config)
        assert s.peticiones == []
        config.ca_pem = ca
        assert llm.probar(config).startswith("Conexión correcta")
    finally:
        s.http.shutdown()
        s.http.server_close()


# --- Capacidades del modelo


def capacidades(*admitidos):
    def responder(cuerpo):
        if "Responde solo: OK" in cuerpo["messages"][0]["content"]:
            return "OK"
        tipo = cuerpo.get("response_format", {}).get("type", "texto")
        return {"ciudad": "Valencia"} if tipo in admitidos else (400, "{}")

    return responder


@pytest.mark.parametrize(
    ("admitidos", "texto"),
    [
        (["json_schema", "json_object", "texto"], "esquema JSON, objeto JSON, solo instrucciones"),
        (["texto"], "admitida: solo instrucciones."),
        ([], "admitida: ninguno"),
    ],
)
def test_probar_detecta_los_formatos(config, servidor, admitidos, texto):
    servidor.responder = capacidades(*admitidos)
    assert texto in llm.probar(config)


def test_aceptar_el_formato_no_basta_si_se_ignora(config, servidor):
    servidor.responder = lambda cuerpo: {"ciudad": "Alicante"}
    assert "admitida: ninguno" in llm.probar(config)


@pytest.mark.parametrize(
    ("info", "texto"),
    [
        ({"data": [{"model_name": "m", "model_info": {"max_input_tokens": 32768}}]}, "32768 tok"),
        ({"data": [{"model_name": "otro", "model_info": {"max_input_tokens": 5}}]}, "no informado"),
        ({"data": [{"model_name": "m", "model_info": {"max_input_tokens": None}}]}, "no informado"),
        ({"data": "raro"}, "no informado"),
        (None, "no informado"),
    ],
)
def test_probar_informa_del_contexto(config, servidor, info, texto):
    servidor.info = info
    assert texto in llm.probar(config)


# --- Llamadas con salida JSON

ESQUEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
MENSAJES = [{"role": "system", "content": "sis"}, {"role": "user", "content": "doc"}]


@pytest.fixture
def sin_esperas(monkeypatch):
    monkeypatch.setattr(llm, "ESPERAS", (0, 0))


def completar(config, trazas=None, validar=lambda d: d):
    registrar = (trazas if trazas is not None else []).append
    return llm.completar(config, "op", MENSAJES, ESQUEMA, validar, registrar)


@pytest.mark.parametrize(
    ("formato", "tipo"), [("esquema", "json_schema"), ("objeto", "json_object"), ("texto", None)]
)
def test_formato_de_salida(config, servidor, formato, tipo):
    config.formato = formato
    servidor.responder = lambda cuerpo: {"a": "b"}
    trazas = []
    assert completar(config, trazas) == {"a": "b"}
    cuerpo = servidor.peticiones[0][2]
    assert cuerpo.get("response_format", {}).get("type") == tipo
    assert cuerpo["temperature"] == 0 and cuerpo["max_tokens"] == 4000
    # Sin esquema en el servidor, va en las instrucciones.
    assert ('"properties"' in cuerpo["messages"][0]["content"]) is (formato != "esquema")
    assert cuerpo["messages"][1]["content"] == "doc"
    t = trazas[0]
    assert (t.tokens_entrada, t.tokens_salida, t.error, t.intento) == (100, 20, "", 1)


@pytest.mark.parametrize(
    "texto",
    ['{"a": "b"}', '```json\n{"a": "b"}\n```', '```\n{"a": "b"}```',
     '<think>pienso {"a": 1}</think>\n{"a": "b"}', '  {"a": "b"}\n'],
)  # fmt: skip
def test_respuestas_json_toleradas(config, servidor, texto):
    servidor.responder = lambda cuerpo: texto
    assert completar(config) == {"a": "b"}


@pytest.mark.parametrize("texto", ["", "hola", "[1]", "null", '{"a": ', "[" * 100000])
def test_respuestas_json_invalidas(config, servidor, sin_esperas, texto):
    servidor.responder = lambda cuerpo: texto
    trazas = []
    with pytest.raises(llm.RespuestaInvalida):
        completar(config, trazas)
    assert [t.intento for t in trazas] == [1, 2, 3]
    assert all(t.error for t in trazas)


def test_se_recupera_de_fallos_pasajeros(config, servidor, sin_esperas):
    turnos = iter([(503, "{}"), "no es json", {"a": "b"}])
    servidor.responder = lambda cuerpo: next(turnos)
    trazas = []
    assert completar(config, trazas) == {"a": "b"}
    assert [bool(t.error) for t in trazas] == [True, True, False]


@pytest.mark.parametrize("codigo", [400, 401, 403, 404])
def test_no_insiste_en_fallos_permanentes(config, servidor, sin_esperas, codigo):
    servidor.responder = lambda cuerpo: (codigo, "{}")
    with pytest.raises(llm.LLMNoDisponible):
        completar(config)
    assert len(servidor.peticiones) == 1


def test_respuesta_cortada(config, servidor, sin_esperas):
    servidor.cuerpo = json.dumps(respuesta('{"a": "b"}', fin="length"))
    with pytest.raises(llm.LLMNoDisponible, match="cortada"):
        completar(config)
    assert len(servidor.peticiones) == 1


def test_servidor_caido_se_reintenta(config, sin_esperas):
    config.url = "http://127.0.0.1:1/v1"
    trazas = []
    with pytest.raises(llm.LLMNoDisponible, match="No se puede conectar"):
        completar(config, trazas)
    assert len(trazas) == 3


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("maximo", [1, 3])
def test_llamadas_simultaneas_limitadas(config, servidor, maximo):
    config.concurrencia = maximo
    activas, pico, cerrojo = 0, 0, threading.Lock()

    def responder(cuerpo):
        nonlocal activas, pico
        with cerrojo:
            activas += 1
            pico = max(pico, activas)
        time.sleep(0.2)
        with cerrojo:
            activas -= 1
        return {"a": "b"}

    servidor.responder = responder

    def trabajar():
        try:
            completar(config)
        finally:
            connection.close()

    hilos = [threading.Thread(target=trabajar) for _ in range(6)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(servidor.peticiones) == 6
    assert pico == maximo


def test_un_error_libera_el_turno(config, servidor, sin_esperas):
    config.concurrencia = 1
    servidor.responder = lambda cuerpo: (500, "{}")
    for _ in range(2):
        with pytest.raises(llm.LLMNoDisponible):
            completar(config)
    with connection.cursor() as c:
        c.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")
        assert c.fetchone() == (0,)
