import io
import socket
import threading
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from api import limites
from api.models import ConfigAPI, TokenAPI, huella
from auditoria.models import Evento
from configuracion.models import LimitesSubida, TipoExpediente
from cuentas.models import IntentoAcceso
from solicitudes.models import Envio, Fichero, Solicitud
from solicitudes.tasks import extraer_envio, procesar_fichero

from . import pdfs
from .test_ingesta import NOMBRE, PDF, almacenados, hacer_zip, ingestar_zip

pytestmark = pytest.mark.django_db
URL = "/api/v1/envios/"
RUTA = "/solicitudes/2026-001234-000001/"


@pytest.fixture(autouse=True)
def activa(db):
    ConfigAPI(pk=1, activa=True, min_disco=1).save()


@pytest.fixture
def crear_token(tipo):
    def crear(nombre="RPA", tipos=None, **otros):
        datos = {
            "caduca": timezone.localdate() + timedelta(days=30), "todos_los_tipos": tipos is None
        }  # fmt: skip
        t = TokenAPI(nombre=nombre, **(datos | otros))
        clave = t.generar()
        t.save()
        t.tipos.set(tipos or [])
        return t, clave

    return crear


@pytest.fixture
def clave(crear_token):
    return crear_token()[1]


def zip_subido(ficheros=None, nombre=NOMBRE, datos=None):
    return SimpleUploadedFile(nombre, hacer_zip(ficheros).getvalue() if datos is None else datos)


def enviar(client, clave, fichero=None, campo="fichero", **otros):
    datos = {campo: fichero if fichero is not None else zip_subido()}
    cabeceras = {"HTTP_AUTHORIZATION": f"Bearer {clave}"} if clave is not None else {}
    meta = {k: otros.pop(k) for k in list(otros) if k.isupper()}
    return client.post(URL, datos | otros, **cabeceras, **meta)


def consultar(client, clave, pk):
    return client.get(f"{URL}{pk}/", HTTP_AUTHORIZATION=f"Bearer {clave}")


# --- Envío


def test_enviar(client, clave, datos):
    r = enviar(client, clave)
    d = r.json()
    e = Envio.objects.get()
    assert r.status_code == 201 and r["Cache-Control"] == "no-store"
    assert d == {
        "id": e.pk, "expediente": "2026-001234-000001", "aportacion": 1, "sha256": e.sha256,
        "estado": "pendiente", "error": "", "ficheros": {}, "repetido": False,
    }  # fmt: skip
    assert (e.usuario, e.token.nombre, e.sustituye) == (None, "RPA", False)
    t = TokenAPI.objects.get()
    assert t.ultimo_uso and t.ultima_ip == "127.0.0.1"


def test_mismo_resultado_que_por_la_web(client, clave, gestor):
    contenido = hacer_zip({"a.pdf": PDF, "b.txt": b"x"}).getvalue()
    enviar(client, clave, zip_subido(datos=contenido))
    gestor.post(
        "/subir/", {"ficheros": [zip_subido(nombre="2026-001234-000002.zip", datos=contenido)]}
    )
    for e in Envio.objects.all():
        extraer_envio(e.pk)
    por_envio = [
        list(e.ficheros.values_list("ruta_original", "sha256", "estado", "formato"))
        for e in Envio.objects.all()
    ]
    assert por_envio[0] == por_envio[1] and len(por_envio[0]) == 2


def test_un_segundo_zip_anade(client, clave):
    enviar(client, clave)
    r = enviar(client, clave, zip_subido({"b.pdf": PDF + b"2"}, "2026-001234-000001_2.zip"))
    assert r.json()["aportacion"] == 2
    assert [e.version for e in Solicitud.objects.get().vigentes()] == [1, 2]


def test_sustituir_exige_permiso(client, crear_token):
    _, sin = crear_token("sin")
    _, con = crear_token("con", puede_sustituir=True)
    enviar(client, sin)
    otro = {"b.pdf": PDF + b"2"}
    r = enviar(client, sin, zip_subido(otro), modo="sustituir")
    assert r.status_code == 403 and r.json()["error"] == "sustituir_no_permitido"
    assert enviar(client, con, zip_subido(otro), modo="sustituir").status_code == 201
    assert [e.version for e in Solicitud.objects.get().vigentes()] == [2]


@pytest.mark.parametrize(
    ("fichero", "codigo"),
    [
        (zip_subido(nombre="malo.zip"), 422), (zip_subido(datos=b"no"), 422),
        (zip_subido(datos=b""), 422), (zip_subido({"../a": b"x"}), 422),
        (zip_subido(nombre="2026-999999-000001.zip"), 422),
        (zip_subido(nombre="2026-001234-000001.pdf"), 422),
    ],
)  # fmt: skip
def test_zip_no_valido(client, clave, datos, fichero, codigo):
    fichero.seek(0)
    r = enviar(client, clave, fichero)
    assert r.status_code == codigo and r.json()["error"] == "zip_no_valido"
    assert not Envio.objects.exists() and almacenados(datos) == []


def test_peticiones_mal_formadas(client, clave):
    assert enviar(client, clave, campo="otro").status_code == 400
    assert enviar(client, clave, fichero="texto").status_code == 400
    assert enviar(client, clave, otro=zip_subido()).status_code == 400
    assert enviar(client, clave, fichero=[zip_subido(), zip_subido()]).status_code == 400
    assert enviar(client, clave, modo="raro").status_code == 400
    r = client.post(
        URL, b"--x\r\nbasura", content_type="multipart/form-data; boundary=x",
        HTTP_AUTHORIZATION=f"Bearer {clave}",
    )  # fmt: skip
    assert r.status_code == 400
    r = client.post(
        URL, b"{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {clave}"
    )
    assert r.status_code == 400 and r.json()["error"] == "fichero_obligatorio"
    assert client.get(URL, HTTP_AUTHORIZATION=f"Bearer {clave}").status_code == 405
    assert not Envio.objects.exists()


def test_demasiado_grande(client, clave):
    LimitesSubida(pk=1, max_zip_mb=1).save()
    assert enviar(client, clave, zip_subido(datos=b"x" * 1_500_000)).status_code == 413
    assert enviar(client, clave, zip_subido(datos=b"x" * 3_000_000)).status_code == 413


# --- Reenvíos


def test_reenviar_no_duplica(client, clave, datos):
    primero = enviar(client, clave).json()
    guardados = len(almacenados(datos))
    for _ in range(2):
        r = enviar(client, clave)
        assert r.status_code == 200
        assert r.json() == primero | {"repetido": True}
    assert Envio.objects.count() == 1 and len(almacenados(datos)) == guardados
    assert ProcrastinateJob.objects.count() == 1


def test_zip_generado_de_nuevo_con_lo_mismo(client, clave):
    contenido = {"a.pdf": PDF, "b.txt": b"x"}
    enviar(client, clave, zip_subido(contenido))
    extraer_envio(Envio.objects.get().pk)
    otro = hacer_zip({"b.txt": b"x", "carpeta/otro nombre.pdf": PDF})
    r = enviar(client, clave, zip_subido(datos=otro.getvalue()))
    assert r.status_code == 200 and r.json()["repetido"] and Envio.objects.count() == 1


def test_lo_nuevo_junto_a_lo_repetido_si_se_anade(client, clave):
    enviar(client, clave, zip_subido({"a.pdf": PDF}))
    extraer_envio(Envio.objects.get().pk)
    r = enviar(client, clave, zip_subido({"a.pdf": PDF, "b.pdf": PDF + b"2"}))
    assert r.status_code == 201
    extraer_envio(r.json()["id"])
    estados = dict(Fichero.objects.filter(envio__version=2).values_list("ruta_original", "estado"))
    assert estados == {"a.pdf": "duplicado", "b.pdf": "pendiente"}


@pytest.mark.parametrize("motivo", ["fallido", "sustituido", "fichero con error"])
def test_se_vuelve_a_aceptar_si_lo_anterior_no_cuenta(client, clave, crear_usuario, motivo):
    enviar(client, clave, zip_subido({"a.pdf": PDF}))
    e = Envio.objects.get()
    extraer_envio(e.pk)
    nuevo = zip_subido({"a.pdf": PDF})
    if motivo == "fallido":
        Envio.objects.update(estado="error")
    elif motivo == "sustituido":
        ingestar_zip(hacer_zip({"z.pdf": PDF + b"9"}), NOMBRE, crear_usuario("u"), sustituye=True)
    else:
        Fichero.objects.update(estado="error")
        nuevo = zip_subido({"otro.pdf": PDF})
    assert enviar(client, clave, nuevo).status_code == 201


def test_sustituir_por_lo_mismo(client, crear_token):
    _, clave = crear_token(puede_sustituir=True)
    enviar(client, clave)
    assert enviar(client, clave, modo="sustituir").status_code == 200  # ya es lo único
    enviar(client, clave, zip_subido({"b.pdf": PDF + b"2"}))
    r = enviar(client, clave, modo="sustituir")  # ahora sí cambia algo
    assert r.status_code == 201 and len(Solicitud.objects.get().vigentes()) == 1


def test_zip_con_un_fichero_danado_no_se_da_por_repetido(client, clave):
    import zipfile

    enviar(client, clave, zip_subido({"a.pdf": PDF}))
    extraer_envio(Envio.objects.get().pk)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.pdf", PDF)
        z.writestr("m.pdf", b"%PDF-contenido-marcado")
    datos = b.getvalue().replace(b"contenido-marcado", b"contenido-alterad")
    assert enviar(client, clave, zip_subido(datos=datos)).status_code == 201


def test_la_web_sigue_creando_aportaciones(gestor, tipo):
    for _ in range(2):
        gestor.post("/subir/", {"ficheros": [zip_subido()]})
    assert Envio.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_reenvios_simultaneos(datos, crear_usuario):
    TipoExpediente.objects.create(codigo="001234", nombre="x")
    t = TokenAPI(nombre="x", caduca=timezone.localdate(), todos_los_tipos=True)
    t.generar()
    t.save()
    contenido, r, salida = hacer_zip().getvalue(), [], threading.Barrier(5)

    def trabajar():
        try:
            salida.wait()
            r.append(ingestar_zip(io.BytesIO(contenido), NOMBRE, token=t, reutilizar=True)[1])
        finally:
            connection.close()

    hilos = [threading.Thread(target=trabajar) for _ in range(5)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert sorted(r) == [False] * 4 + [True] and Envio.objects.count() == 1
    assert len(almacenados(datos)) == 1


# --- Token


@pytest.mark.parametrize(
    "cabecera",
    [None, "", "Bearer", "Bearer ", "Bearer sol_inventado", "Basic {}", "{}", "Bearer {}x",
     "Bearer ñ", "Bearer " + "x" * 5000],
)  # fmt: skip
def test_token_ausente_o_invalido(client, clave, cabecera):
    meta = {} if cabecera is None else {"HTTP_AUTHORIZATION": cabecera.format(clave)}
    r = client.post(URL, {"fichero": zip_subido()}, **meta)
    assert r.status_code == 401 and r["WWW-Authenticate"] == "Bearer"
    assert not Envio.objects.exists()


@pytest.mark.parametrize("cambio", ["revocado", "caducado"])
def test_revocado_o_caducado(client, crear_token, cambio):
    t, clave = crear_token()
    assert enviar(client, clave).status_code == 201
    TokenAPI.objects.update(
        **({"revocado": timezone.now()} if cambio == "revocado"
           else {"caduca": timezone.localdate() - timedelta(days=1)})
    )  # fmt: skip
    assert enviar(client, clave).status_code == 401
    assert consultar(client, clave, Envio.objects.get().pk).status_code == 401
    e = Evento.objects.first()
    assert (e.accion, e.nombre) == ("API: acceso denegado", "RPA (automático)")


def test_caduca_al_terminar_el_dia(client, crear_token):
    assert enviar(client, crear_token(caduca=timezone.localdate())[1]).status_code == 201


@pytest.mark.parametrize(
    ("redes", "ip", "codigo"),
    [("", "9.9.9.9", 201), ("10.0.0.1", "10.0.0.1", 201), ("10.0.0.1", "10.0.0.2", 403),
     ("10.0.0.0/24\n192.168.1.0/24", "192.168.1.7", 201), ("10.0.0.0/24", "10.0.1.1", 403),
     ("2001:db8::/32", "2001:db8::5", 201), ("2001:db8::/32", "10.0.0.1", 403),
     ("10.0.0.0/8", "no-es-ip", 403)],
)  # fmt: skip
def test_direcciones(client, crear_token, redes, ip, codigo):
    assert enviar(client, crear_token(redes=redes)[1], REMOTE_ADDR=ip).status_code == codigo


def test_no_se_falsea_la_direccion(client, crear_token):
    clave = crear_token(redes="10.0.0.1")[1]
    r = enviar(client, clave, REMOTE_ADDR="6.6.6.6", HTTP_X_FORWARDED_FOR="10.0.0.1")
    assert r.status_code == 403


def test_tipos_permitidos(client, crear_token, tipo):
    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro")
    _, clave = crear_token(tipos=[otro])
    r = enviar(client, clave)
    assert r.status_code == 403 and r.json()["error"] == "tipo_no_permitido"
    assert enviar(client, clave, zip_subido(nombre="2026-000002-000001.zip")).status_code == 201


def test_borrar_el_unico_tipo_no_los_permite_todos(client, crear_token, tipo):
    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro")
    _, clave = crear_token(tipos=[otro])
    otro.delete()
    assert enviar(client, clave).status_code == 403


def test_el_token_no_da_acceso_a_nada_mas(client, clave):
    enviar(client, clave)
    meta = {"HTTP_AUTHORIZATION": f"Bearer {clave}"}
    for ruta in ("/", RUTA, "/subir/", "/admin/tokens/", "/admin/estado/"):
        assert client.get(ruta, **meta).status_code == 302
    r = client.post("/subir/", {"ficheros": [zip_subido()]}, **meta)
    assert r.status_code == 302 and Envio.objects.count() == 1


def test_una_sesion_no_sirve_en_la_api(gestor, crear_usuario, admin):
    for cliente in (gestor, admin):
        assert enviar(cliente, None).status_code == 401


def test_solo_se_consulta_lo_propio(client, crear_token, crear_usuario):
    _, uno = crear_token("uno")
    _, dos = crear_token("dos")
    pk = enviar(client, uno).json()["id"]
    web = ingestar_zip(hacer_zip(), "2026-001234-000002.zip", crear_usuario("u"))
    assert consultar(client, uno, pk).status_code == 200
    for otro in (pk, web.pk, 999999):
        assert consultar(client, dos, otro).status_code == 404
    # Si lo repetido es de otro, no se da su identificador.
    r = enviar(client, dos)
    assert r.status_code == 200 and r.json()["id"] is None


def test_consultar_el_estado_sin_datos_de_documentos(client, clave):
    pk = enviar(client, clave, zip_subido({"DNI de Ana.pdf": PDF, "x.txt": b"x"})).json()["id"]
    extraer_envio(pk)
    r = consultar(client, clave, pk)
    assert r.json()["estado"] == "extraido"
    assert r.json()["ficheros"] == {"no_procesado": 1, "pendiente": 1}
    assert "Ana" not in r.content.decode()


def test_se_guarda_solo_la_huella(crear_token):
    t, clave = crear_token()
    with connection.cursor() as c:
        c.execute("SELECT * FROM api_tokenapi")
        fila = str(c.fetchall())
    assert clave not in fila and huella(clave) in fila and len(clave) > 40


def test_un_origen_y_solo_uno(client, clave, crear_usuario):
    enviar(client, clave)
    for cambio in ({"usuario": crear_usuario("u")}, {"token": None}):
        from django.db import transaction

        with pytest.raises(IntegrityError), transaction.atomic():
            Envio.objects.update(**cambio)


# --- Antes de leer el cuerpo


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("cabecera", ["", "Authorization: Bearer sol_falso\r\n"])
def test_sin_token_no_se_lee_el_cuerpo(live_server, cabecera):
    """Responde con solo las cabeceras: no espera los 100 MB anunciados."""
    p = urlsplit(live_server.url)
    with socket.create_connection((p.hostname, p.port), timeout=10) as s:
        s.sendall(
            f"POST {URL} HTTP/1.1\r\nHost: {p.netloc}\r\n{cabecera}"
            "Content-Type: multipart/form-data; boundary=x\r\n"
            "Content-Length: 100000000\r\n\r\n".encode()
        )
        assert b" 401 " in s.recv(200)


@pytest.mark.django_db(transaction=True)
def test_demasiado_grande_se_rechaza_sin_leerlo(live_server, tipo):
    LimitesSubida(pk=1, max_zip_mb=1).save()
    ConfigAPI(pk=1, activa=True, min_disco=1).save()
    t = TokenAPI(nombre="x", caduca=timezone.localdate(), todos_los_tipos=True)
    clave = t.generar()
    t.save()
    p = urlsplit(live_server.url)
    with socket.create_connection((p.hostname, p.port), timeout=10) as s:
        s.sendall(
            f"POST {URL} HTTP/1.1\r\nHost: {p.netloc}\r\nAuthorization: Bearer {clave}\r\n"
            "Content-Type: multipart/form-data; boundary=x\r\n"
            "Content-Length: 100000000\r\n\r\n".encode()
        )
        assert b" 413 " in s.recv(200)


@pytest.mark.django_db(transaction=True)
def test_subida_cortada(live_server, tipo, datos):
    ConfigAPI(pk=1, activa=True, min_disco=1).save()
    t = TokenAPI(nombre="x", caduca=timezone.localdate(), todos_los_tipos=True)
    clave = t.generar()
    t.save()
    p = urlsplit(live_server.url)
    with socket.create_connection((p.hostname, p.port), timeout=10) as s:
        s.sendall(
            f"POST {URL} HTTP/1.1\r\nHost: {p.netloc}\r\nAuthorization: Bearer {clave}\r\n"
            "Content-Type: multipart/form-data; boundary=x\r\nContent-Length: 100000\r\n\r\n"
            f'--x\r\nContent-Disposition: form-data; name="fichero"; filename="{NOMBRE}"\r\n'
            "Content-Type: application/zip\r\n\r\nPK".encode()
        )
        s.shutdown(socket.SHUT_WR)
        s.recv(200)
    assert not Envio.objects.exists() and almacenados(datos) == []


# --- Límites y saturación


def test_limite_por_token(client, crear_token):
    _, uno = crear_token("uno", por_minuto=3)
    _, dos = crear_token("dos", por_minuto=3)
    assert [enviar(client, uno).status_code for _ in range(4)] == [201, 200, 200, 429]
    r = enviar(client, uno)
    assert r["Retry-After"] == "60"
    antes = IntentoAcceso.objects.count()
    enviar(client, uno)  # insistir no alarga la espera
    assert IntentoAcceso.objects.count() == antes
    assert enviar(client, dos).status_code == 200


def test_fallos_por_direccion_no_afectan_a_un_token_valido(client, clave):
    for _ in range(limites.FALLOS_POR_IP):
        assert enviar(client, "sol_malo").status_code == 401
    antes = Evento.objects.count()
    assert enviar(client, "sol_malo").status_code == 429
    assert Evento.objects.count() == antes  # no inunda la auditoría
    assert enviar(client, "sol_malo", REMOTE_ADDR="10.0.0.9").status_code == 401
    assert enviar(client, clave).status_code == 201


def test_cola_llena(client, clave):
    ConfigAPI.objects.update(max_cola=1)
    assert enviar(client, clave).status_code == 201
    r = enviar(client, clave, zip_subido({"b.pdf": PDF + b"2"}))
    assert r.status_code == 503 and r["Retry-After"] == "300"
    assert consultar(client, clave, Envio.objects.get().pk).status_code == 200


def test_disco_lleno(client, clave, monkeypatch):
    uso = type("U", (), {"free": 4, "total": 1000})
    monkeypatch.setattr(limites.shutil, "disk_usage", lambda r: uso)
    r = enviar(client, clave)
    assert r.status_code == 503 and "espacio" in r.json()["mensaje"]


def test_desactivada(client, clave):
    ConfigAPI.objects.update(activa=False)
    r = enviar(client, clave)
    assert r.status_code == 403 and r.json()["error"] == "api_desactivada"
    ConfigAPI.objects.all().delete()
    assert enviar(client, clave).status_code == 403


def test_sin_https_no_se_redirige(client, clave, settings):
    settings.SECURE_SSL_REDIRECT = True
    r = enviar(client, clave)
    assert r.status_code == 403 and r.json()["error"] == "https_obligatorio"
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    assert enviar(client, clave, HTTP_X_FORWARDED_PROTO="https").status_code == 201


# --- Prioridad


def test_lo_automatico_tiene_menos_prioridad(client, clave, gestor):
    enviar(client, clave)
    gestor.post("/subir/", {"ficheros": [zip_subido(nombre="2026-001234-000002.zip")]})
    for e in Envio.objects.order_by("pk"):
        extraer_envio(e.pk)
    prioridades = {
        e.token_id is not None: set(
            ProcrastinateJob.objects.filter(
                task_name=procesar_fichero.name, args__fichero_id=e.ficheros.get().pk
            ).values_list("priority", flat=True)
        )
        for e in Envio.objects.all()
    }
    assert prioridades == {True: {-10}, False: {0}}
    assert set(
        ProcrastinateJob.objects.filter(task_name=extraer_envio.name).values_list(
            "priority", flat=True
        )
    ) == {-10, 0}


@pytest.mark.django_db(transaction=True)
def test_la_cola_atiende_antes_a_las_personas(datos, crear_usuario, monkeypatch):
    from procrastinate.contrib.django import app

    TipoExpediente.objects.create(codigo="001234", nombre="x")
    t = TokenAPI(nombre="x", caduca=timezone.localdate(), todos_los_tipos=True)
    t.generar()
    t.save()
    for n in range(3):
        ingestar_zip(
            hacer_zip({"a.pdf": pdfs.pdf(pdfs.textual)}), f"2026-001234-00000{n}.zip", token=t
        )
    u = crear_usuario("ana", "gestor")
    ingestar_zip(hacer_zip({"a.pdf": pdfs.pdf(pdfs.textual)}), "2026-001234-000009.zip", u)
    while ProcrastinateJob.objects.filter(status="todo").exists():
        with app.replace_connector(app.connector.get_worker_connector()) as worker:
            worker.run_worker(
                wait=False, concurrency=1, install_signal_handlers=False, listen_notify=False
            )
    with connection.cursor() as c:
        c.execute(
            "SELECT j.priority FROM procrastinate_jobs j JOIN procrastinate_events e"
            " ON e.job_id = j.id AND e.type = 'started' WHERE j.queue_name IN ('ingesta', 'llm')"
            " ORDER BY e.at"
        )
        orden = [p for (p,) in c.fetchall()]
    assert orden == sorted(orden, reverse=True) and set(orden) == {0, -10}


# --- Auditoría y pantallas


def test_auditoria(client, clave):
    enviar(client, clave)
    enviar(client, clave)
    enviar(client, clave, zip_subido(nombre="malo.zip"))
    eventos = Evento.objects.order_by("pk").values_list(
        "accion", "nombre", "ip", "expediente", "detalle"
    )
    quien = ("RPA (automático)", "127.0.0.1")
    assert list(eventos) == [
        ("aportar documentación", *quien, "2026-001234-000001", "añade"),
        ("API: envío repetido", *quien, "2026-001234-000001", ""),
        ("API: envío rechazado", *quien, "", "zip_no_valido"),
    ]
    assert clave not in str(list(Evento.objects.values()))


def test_se_ve_el_origen(client, clave, crear_usuario):
    enviar(client, clave)
    client.force_login(crear_usuario("g", "gestor"), "cuentas.backends.LocalBackend")
    assert "RPA (automático)" in client.get(RUTA).content.decode()


def formulario(**cambios):
    return {
        "nombre": "RPA", "caduca": (timezone.localdate() + timedelta(days=10)).isoformat(),
        "todos_los_tipos": "on", "redes": "", "por_minuto": 60,
    } | cambios  # fmt: skip


def test_crear_se_muestra_una_vez(admin, tipo, client, caplog):
    caplog.set_level("DEBUG")
    r = admin.post("/admin/tokens/nuevo/", formulario())
    import re

    clave = re.search(r'value="(sol_[\w-]{43})"', r.content.decode())[1]
    assert r["Cache-Control"] == "private, no-store"
    assert clave not in admin.get("/admin/tokens/").content.decode()
    assert clave not in str(list(Evento.objects.values()))
    assert TokenAPI.objects.get().creado_por.username == "emergencia"
    assert Evento.objects.filter(accion="crear token").exists()
    # Recargar no crea otro: el nombre ya existe.
    r = admin.post("/admin/tokens/nuevo/", formulario())
    assert "sol_" not in r.content.decode() and TokenAPI.objects.count() == 1
    assert enviar(client, clave).status_code == 201


@pytest.mark.parametrize(
    "cambio",
    [{"nombre": ""}, {"caduca": "2020-01-01"}, {"caduca": "2099-01-01"}, {"caduca": "x"},
     {"redes": "no"}, {"redes": "10.0.0.1/8"}, {"por_minuto": 0}, {"todos_los_tipos": ""}],
)  # fmt: skip
def test_token_no_valido(admin, cambio):
    r = admin.post("/admin/tokens/nuevo/", formulario(**cambio))
    assert "errorlist" in r.content.decode() and not TokenAPI.objects.exists()


def test_todos_o_algunos_tipos(admin, tipo):
    admin.post("/admin/tokens/nuevo/", formulario(tipos=[tipo.pk]))
    assert not TokenAPI.objects.exists()
    admin.post("/admin/tokens/nuevo/", formulario(tipos=[tipo.pk], todos_los_tipos=""))
    assert list(TokenAPI.objects.get().tipos.all()) == [tipo]


def test_revocar(admin, crear_token, client):
    t, clave = crear_token()
    admin.post(f"/admin/tokens/{t.pk}/revocar/")
    antes = TokenAPI.objects.get().revocado
    assert antes and enviar(client, clave).status_code == 401
    admin.post(f"/admin/tokens/{t.pk}/revocar/")
    assert TokenAPI.objects.get().revocado == antes
    r = admin.get("/admin/tokens/").content.decode()
    assert "Revocado el" in r and "<button>Revocar" not in r
    assert Evento.objects.filter(accion="revocar token").exists()


def test_configurar(admin):
    datos = {"activa": "", "max_dias": 30, "max_cola": 10, "min_disco": 5}
    admin.post("/admin/tokens/", datos)
    c = ConfigAPI.actual()
    assert (c.activa, c.max_dias) == (False, 30)
    fecha = (timezone.localdate() + timedelta(days=31)).isoformat()
    admin.post("/admin/tokens/nuevo/", formulario(caduca=fecha))
    assert not TokenAPI.objects.exists()
    admin.post("/admin/tokens/", datos | {"min_disco": 0})
    assert ConfigAPI.actual().min_disco == 5


@pytest.mark.parametrize(("dias", "revocado", "avisa"), [(29, False, True), (31, False, False),
                                                         (29, True, False)])  # fmt: skip
def test_aviso_de_caducidad(admin, crear_token, dias, revocado, avisa):
    crear_token(
        "RPA Ayudas", caduca=timezone.localdate() + timedelta(days=dias),
        revocado=timezone.now() if revocado else None,
    )  # fmt: skip
    assert ("RPA Ayudas" in admin.get("/admin/estado/").content.decode()) is avisa


def test_el_nombre_se_muestra_escapado(admin, crear_token, client):
    _, clave = crear_token("<script>x</script>")
    enviar(client, clave)
    for ruta in ("/admin/tokens/", RUTA, "/admin/auditoria/", "/admin/estado/"):
        assert "<script>x" not in admin.get(ruta).content.decode()


def test_un_token_con_envios_no_se_borra(client, crear_token):
    from django.db.models import ProtectedError

    t, clave = crear_token()
    enviar(client, clave)
    with pytest.raises(ProtectedError):
        t.delete()


def test_el_borrado_por_conservacion_funciona_con_envios_de_la_api(client, clave):
    from operacion import conservacion
    from operacion.models import ConfigConservacion

    enviar(client, clave)
    ConfigConservacion(pk=1, dias=1).save()
    Envio.objects.update(recibido=timezone.now() - timedelta(days=2))
    Solicitud.objects.update(estado="revisable")
    assert conservacion.purgar() == 1 and TokenAPI.objects.exists()


def test_mensajes_de_error_de_la_api_sin_cambios(client, clave, datos):
    """La pantalla explica cómo resolverlo; la API mantiene su texto, que leen programas."""
    r = enviar(client, clave, zip_subido({"../a": b"x"}))
    assert r.json()["mensaje"] == "El ZIP contiene rutas no permitidas"
