import os
import signal
import subprocess
import sys
import time
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from operacion import recuperacion
from operacion.recuperacion import AGOTADO, MAXIMO, muertas, recuperar
from solicitudes.models import Documento, Envio, Fichero, Informe, Solicitud
from solicitudes.tasks import analizar_documento, extraer_envio, procesar_fichero

from . import pdfs
from .test_ingesta import NOMBRE, hacer_zip, ingestar_zip

pytestmark = pytest.mark.django_db


def sql(consulta, *parametros):
    with connection.cursor() as c:
        c.execute(consulta, parametros)
        return c.fetchall() if c.description else None


def hacer_viejos():
    for modelo in (Envio, Fichero, Documento, Informe):
        modelo.objects.exclude(huerfano_desde=None).update(
            huerfano_desde=timezone.now() - timedelta(minutes=3)
        )


def dos_pasadas():
    primera = recuperar()
    hacer_viejos()
    return primera, recuperar()


def encoladas(tarea):
    return ProcrastinateJob.objects.filter(task_name=tarea.name, status="todo").count()


@pytest.fixture
def documento(crear_fichero):
    return Documento.objects.create(fichero=crear_fichero(estado="procesado"), estado="analizando")


def en_marcha(tarea, latido=None, **args):
    """Tarea empezada por un worker con el último latido hace `latido` segundos."""
    pk = tarea.defer(**args)
    worker = None
    if latido is not None:
        worker = sql(
            "INSERT INTO procrastinate_workers (last_heartbeat)"
            " VALUES (now() - %s * interval '1 second') RETURNING id", latido,
        )[0][0]  # fmt: skip
    sql("UPDATE procrastinate_jobs SET status='doing', worker_id=%s WHERE id=%s", worker, pk)
    return pk


# --- Qué es huérfano


@pytest.mark.parametrize(("latido", "muerta"), [(None, True), (300, True), (5, False)])
def test_tareas_muertas(documento, latido, muerta):
    en_marcha(analizar_documento, latido, documento_id=documento.pk)
    assert muertas().exists() is muerta
    assert dos_pasadas() == (0, int(muerta))
    documento.refresh_from_db()
    assert documento.estado == ("pendiente" if muerta else "analizando")
    assert encoladas(analizar_documento) == int(muerta)


def test_en_la_cola_no_es_huerfano(documento):
    Documento.objects.update(estado="pendiente")
    analizar_documento.defer(documento_id=documento.pk)
    assert dos_pasadas() == (0, 0)
    assert encoladas(analizar_documento) == 1


def test_la_tarea_de_otro_no_cuenta(documento):
    analizar_documento.defer(documento_id=documento.pk + 1)
    assert dos_pasadas() == (0, 1)


def test_se_espera_antes_de_actuar(documento):
    assert recuperar() == 0 and recuperar() == 0
    documento.refresh_from_db()
    assert documento.huerfano_desde and encoladas(analizar_documento) == 0


@pytest.mark.parametrize("fin", ["termina", "se encola"])
def test_deja_de_ser_huerfano(documento, fin):
    """Entre guardar y encolar pasa un instante: no debe contar para más tarde."""
    recuperar()
    if fin == "termina":
        Documento.objects.update(estado="analizado")
    else:
        analizar_documento.defer(documento_id=documento.pk)
    hacer_viejos()
    recuperar()
    documento.refresh_from_db()
    assert documento.huerfano_desde is None and documento.recuperaciones == 0


# --- Recuperación de cada elemento


@pytest.mark.parametrize("estado", ["pendiente", "procesando"])
def test_fichero(crear_fichero, estado):
    f = crear_fichero(estado=estado)
    dos_pasadas()
    f.refresh_from_db()
    assert (f.estado, f.recuperaciones) == ("pendiente", 1)
    assert encoladas(procesar_fichero) == 1
    assert Solicitud.objects.get().estado == "procesando"


def test_envio(tipo, crear_usuario):
    e = ingestar_zip(hacer_zip(), NOMBRE, crear_usuario("ana"))
    sql("DELETE FROM procrastinate_jobs")
    dos_pasadas()
    assert encoladas(extraer_envio) == 1
    extraer_envio(e.pk)
    e.refresh_from_db()
    assert e.estado == "extraido"


def test_informe(documento):
    envio = documento.fichero.envio
    i = Informe.objects.create(
        solicitud=envio.solicitud, envio=envio, version=1, usuario=envio.usuario, datos={},
        estado="generando",
    )  # fmt: skip
    Documento.objects.update(estado="analizado")
    dos_pasadas()
    i.refresh_from_db()
    assert i.estado == "pendiente"


def test_un_analisis_que_revive_no_pisa(documento):
    import uuid

    from solicitudes.tasks import _guardar

    token = uuid.uuid4()
    Documento.objects.update(analisis=token)
    dos_pasadas()
    _guardar(documento.pk, token, {"estado": "analizado"}, [])
    documento.refresh_from_db()
    assert documento.estado == "pendiente"


def test_lo_que_siempre_se_interrumpe_acaba_en_error(documento):
    for _ in range(MAXIMO):
        dos_pasadas()
        sql("DELETE FROM procrastinate_jobs")
    assert Documento.objects.get().recuperaciones == MAXIMO
    dos_pasadas()
    d = Documento.objects.get()
    assert (d.estado, d.error) == ("error", AGOTADO)
    assert encoladas(analizar_documento) == 0
    assert Solicitud.objects.get().estado == "revisable"


def test_reintentar_a_mano_pone_la_cuenta_a_cero(documento, gestor):
    Documento.objects.update(estado="error", recuperaciones=MAXIMO)
    Fichero.objects.update(estado="error", recuperaciones=MAXIMO)
    gestor.post(f"/documentos/{documento.pk}/analizar/")
    gestor.post(f"/ficheros/{documento.fichero_id}/reintentar/")
    assert Documento.objects.get().recuperaciones == 0
    assert Fichero.objects.get().recuperaciones == 0


def test_si_termina_mientras_se_recupera_no_se_toca(documento, monkeypatch):
    original = recuperacion._recuperar

    def con_carrera(modelo, *resto):
        Documento.objects.update(estado="analizado")
        return original(modelo, *resto)

    monkeypatch.setattr(recuperacion, "_recuperar", con_carrera)
    assert dos_pasadas() == (0, 0)
    assert Documento.objects.get().estado == "analizado" and encoladas(analizar_documento) == 0


@pytest.mark.django_db(transaction=True)
def test_una_sola_pasada_a_la_vez(documento):
    import threading

    recuperar()
    hacer_viejos()
    sql("SELECT pg_advisory_lock(%s)", recuperacion.BLOQUEO)
    r = []

    def trabajar():
        r.append(recuperar())
        connection.close()

    h = threading.Thread(target=trabajar)
    h.start()
    h.join()
    sql("SELECT pg_advisory_unlock(%s)", recuperacion.BLOQUEO)
    assert r == [0] and encoladas(analizar_documento) == 0


def test_todos_los_estados_en_curso_estan_cubiertos():
    for modelo, estados, *_ in recuperacion.EN_CURSO:
        resto = set(modelo.Estado.values) - {str(e) for e in estados}
        assert resto <= {
            "extraido", "error", "procesado", "no_procesado", "sin_analizar", "duplicado",
            "analizado", "listo",
        }  # fmt: skip


# --- Interrupción real


@pytest.mark.django_db(transaction=True)
def test_matar_un_worker_a_mitad(tipo, crear_usuario, datos, settings):
    """Un worker de verdad muere (SIGKILL) durante el OCR; otro termina el trabajo."""
    paginas = [pdfs.escaneada] * 12
    ingestar_zip(hacer_zip({"a.pdf": pdfs.pdf(*paginas)}), NOMBRE, crear_usuario("ana"))
    entorno = {
        **os.environ, "POSTGRES_DB": connection.settings_dict["NAME"], "DATOS_DIR": str(datos),
        "DEBUG": "1",
    }  # fmt: skip

    def worker():
        return subprocess.Popen(  # noqa: S603
            [sys.executable, "manage.py", "procrastinate", "worker", "--queues", "ingesta"],
            env=entorno, cwd=settings.BASE_DIR, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip

    def esperar(condicion, segundos=60):
        fin = time.monotonic() + segundos
        while time.monotonic() < fin:
            if condicion():
                return
            time.sleep(0.2)
        pytest.fail("No se ha cumplido a tiempo")

    primero = worker()
    try:
        esperar(lambda: Fichero.objects.filter(estado="procesando", paginas__numero=2).exists())
    finally:
        os.killpg(primero.pid, signal.SIGKILL)
        primero.wait()
    assert Fichero.objects.get().estado == "procesando"
    sql("UPDATE procrastinate_workers SET last_heartbeat = now() - interval '10 minutes'")
    dos_pasadas()
    segundo = worker()
    try:
        esperar(lambda: Fichero.objects.get().estado == "procesado")
    finally:
        os.killpg(segundo.pid, signal.SIGKILL)
        segundo.wait()
    f = Fichero.objects.get()
    assert f.paginas.count() == 12 and f.recuperaciones == 1 and f.documentos.count() == 1


# --- Pantalla


def test_estado(admin, documento):
    Documento.objects.update(estado="error", error="<b>falló</b>")
    en_marcha(analizar_documento, 300, documento_id=documento.pk)
    r = admin.get("/admin/estado/").content.decode()
    assert "sin responder" in r and "Tareas interrumpidas: 1" in r
    assert "&lt;b&gt;falló" in r and "2026-001234-000001" in r
    admin.post("/admin/estado/recuperar/")
    assert not muertas().exists()
    assert "solicitudes.tasks.analizar_documento" in admin.get("/admin/estado/").content.decode()


def test_estado_sin_nada(admin):
    r = admin.get("/admin/estado/").content.decode()
    assert "No hay ningún proceso" in r and "Sin errores" in r


def test_limpieza_del_historial(documento):
    from operacion.tasks import limpieza

    viejo, reciente = (analizar_documento.defer(documento_id=documento.pk) for _ in range(2))
    pendiente = analizar_documento.defer(documento_id=documento.pk)
    sql("UPDATE procrastinate_jobs SET status='succeeded' WHERE id <> %s", pendiente)
    sql(
        "UPDATE procrastinate_events SET at = now() - interval '40 days' WHERE job_id <> %s",
        reciente,
    )
    limpieza(timestamp=0)
    assert set(ProcrastinateJob.objects.values_list("pk", flat=True)) == {reciente, pendiente}
    assert viejo not in (reciente, pendiente)
